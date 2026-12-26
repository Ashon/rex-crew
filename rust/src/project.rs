//! Crews and where they are defined, as bin/rex-crew reads them: home crews
//! (config_home()/crews/NAME/crew.json, whose "root" is the directory they
//! work in), repo crews (ROOT/.rex-crew/crew.json), the registry
//! (state_home()/projects.json), validate_config() and class Project.
//! Writing: Project::save_config(), save_state(), and lock(), the project's
//! lock (L) as a guard.

use crate::crew_err;
use crate::error::{CrewError, Result};
use crate::fsx::{makedirs_named, read_json, strerror, write_json, FsError};
use crate::paths::{
    abspath, basename, config_home, dirname, expanduser, is_file, join, join_all, realpath,
    state_home,
};
use crate::pyrepr::{repr, str_repr, strip, truthy};
use crate::timefmt::now_iso;
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, HashSet};
use std::fs::{File, OpenOptions};
use std::sync::Mutex;

pub const CONFIG_DIR: &str = ".rex-crew";
pub const CONFIG_FILE: &str = "crew.json";
pub const HOME_CREWS_DIR: &str = "crews";
pub const RESERVED_NAMES: [&str; 4] = ["all", "crew", "leader", "user"]; // sorted
pub const SETTINGS: [&str; 2] = ["effort", "model"];

/// NAME_RE.match(name): ^[a-z0-9][a-z0-9_-]{0,31}$, where Python's $ also
/// matches before one final newline ("dev\n" passes).
pub fn name_ok(name: &str) -> bool {
    let name = name.strip_suffix('\n').unwrap_or(name);
    let b = name.as_bytes();
    !b.is_empty()
        && b.len() <= 32
        && (b[0].is_ascii_lowercase() || b[0].is_ascii_digit())
        && b[1..]
            .iter()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || *c == b'_' || *c == b'-')
}

/// slugify(text): lowercased, runs of other characters made "-", "-" and
/// "_" stripped from the ends, 32 at most; "project" when nothing is left.
pub fn slugify(text: &str) -> String {
    let mut slug = String::new();
    let mut in_run = false;
    for c in text.to_lowercase().chars() {
        if c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_' || c == '-' {
            slug.push(c);
            in_run = false;
        } else if !in_run {
            slug.push('-');
            in_run = true;
        }
    }
    let slug = slug.trim_matches(|c| c == '-' || c == '_');
    let slug = if slug.is_empty() { "project" } else { slug };
    slug.chars().take(32).collect()
}

pub fn crews_dir() -> String {
    join(&config_home(), HOME_CREWS_DIR)
}

pub fn home_config_path(name: &str) -> String {
    join_all(&[&crews_dir(), name, CONFIG_FILE])
}

pub fn repo_config_path(root: &str) -> String {
    join_all(&[root, CONFIG_DIR, CONFIG_FILE])
}

pub fn registry_path() -> String {
    join(&state_home(), "projects.json")
}

/// The file a project keeps NAME.SUFFIX in: state_home()/projects/NAME.SUFFIX.
pub fn project_file(name: &str, suffix: &str) -> String {
    join_all(&[&state_home(), "projects", &format!("{}{}", name, suffix)])
}

/// A string field of a JSON object, if it is one.
pub fn get_str<'a>(v: &'a Value, key: &str) -> Option<&'a str> {
    v.get(key).and_then(Value::as_str)
}

/// `read_json(path) or {}`: a missing or unreadable file, and any false
/// value, are {}.
fn read_or_empty(path: &str) -> Result<Value> {
    Ok(match read_json(path)? {
        Some(v) if truthy(&v) => v,
        _ => json!({}),
    })
}

/// home_root(cfg): a home crew's "root", stripped, ~ expanded and resolved,
/// or None.
pub fn home_root(cfg: &Value) -> Option<String> {
    let root = strip(get_str(cfg, "root")?);
    if root.is_empty() {
        return None;
    }
    Some(realpath(&expanduser(root)))
}

pub struct HomeCrew {
    pub config_path: String,
    /// None when its crew.json can't be read or names no root.
    pub root: Option<String>,
}

/// home_crews(): every home crew by name (sorted).
pub fn home_crews() -> BTreeMap<String, HomeCrew> {
    let mut crews = BTreeMap::new();
    let Ok(entries) = std::fs::read_dir(crews_dir()) else {
        return crews;
    };
    for entry in entries.flatten() {
        // A name that isn't UTF-8 can't match NAME_RE.
        let Ok(name) = entry.file_name().into_string() else {
            continue;
        };
        let path = home_config_path(&name);
        if !name_ok(&name) || !is_file(&path) {
            continue;
        }
        let root = read_or_empty(&path).ok().and_then(|cfg| home_root(&cfg));
        crews.insert(
            name,
            HomeCrew {
                config_path: path,
                root,
            },
        );
    }
    crews
}

/// load_registry(): name -> entry, in the file's order. An entry that isn't
/// an object is left out, and so is a "root" or "config" that isn't a
/// string.
pub fn load_registry() -> Result<Map<String, Value>> {
    let Value::Object(reg) = read_or_empty(&registry_path())? else {
        return Ok(Map::new());
    };
    Ok(reg
        .into_iter()
        .filter_map(|(k, v)| match v {
            Value::Object(entry) => Some((
                k,
                Value::Object(
                    entry
                        .into_iter()
                        .filter(|(f, x)| !(f == "root" || f == "config") || x.is_string())
                        .collect(),
                ),
            )),
            _ => None,
        })
        .collect())
}

/// `entry.get(key) or ""` for a registry entry.
fn entry_str<'a>(entry: &'a Value, key: &str) -> &'a str {
    get_str(entry, key).unwrap_or("")
}

/// registered_config(entry): the crew.json a registry entry points at, if
/// it still exists.
pub fn registered_config(entry: &Value) -> Option<String> {
    [
        entry_str(entry, "config").to_string(),
        repo_config_path(entry_str(entry, "root")),
    ]
    .into_iter()
    .find(|p| !p.is_empty() && is_file(p))
}

/// register(name, root, config_path): record a project's name, root and
/// crew.json. Names are unique across home and repo crews.
pub fn register(name: &str, root: &str, config_path: &str) -> Result<()> {
    let real = realpath(config_path);
    let home = home_config_path(name);
    if is_file(&home) && realpath(&home) != real {
        return Err(crew_err!(
            "project name {} is already used by the home crew {}; set a different \"project\" \
             in {}",
            str_repr(name),
            home,
            config_path
        ));
    }
    let mut reg = load_registry()?;
    if let Some(other) = reg.get(name).filter(|o| truthy(o)) {
        if let Some(theirs) = registered_config(other) {
            if realpath(&theirs) != real && realpath(entry_str(other, "root")) != realpath(root) {
                return Err(crew_err!(
                    "project name {} is already used by {}; set a different \"project\" in {}",
                    str_repr(name),
                    theirs,
                    config_path
                ));
            }
        }
    }
    let entry = json!({"root": root, "config": config_path});
    if reg.get(name) != Some(&entry) {
        reg.insert(name.to_string(), entry);
        write_json(&registry_path(), &Value::Object(reg))?;
    }
    Ok(())
}

/// name_taken(name, config_path): the other crew.json that already uses
/// this project name, or None.
pub fn name_taken(name: &str, config_path: &str) -> Result<Option<String>> {
    let real = realpath(config_path);
    let home = home_config_path(name);
    if is_file(&home) && realpath(&home) != real {
        return Ok(Some(home));
    }
    let reg = load_registry()?;
    let entry = reg.get(name).filter(|e| truthy(e));
    Ok(entry
        .and_then(registered_config)
        .filter(|theirs| realpath(theirs) != real))
}

/// home_crews_on(root, but): the home crews that work in root, sorted.
pub fn home_crews_on(root: &str, but: Option<&str>) -> Vec<String> {
    home_crews()
        .into_iter()
        .filter(|(name, crew)| crew.root.as_deref() == Some(root) && Some(name.as_str()) != but)
        .map(|(name, _)| name)
        .collect()
}

/// read_project_state(path): an object whose "crew" maps names to records,
/// whose "leader", when there is one, is a record, and whose
/// "recrew_pending", when there is one, maps names to records. Parts of
/// another shape are left out (the next save drops them).
pub fn read_project_state(path: &str) -> Result<Map<String, Value>> {
    let mut st = match read_or_empty(path)? {
        Value::Object(m) => m,
        _ => Map::new(),
    };
    let crew: Map<String, Value> = match st.get("crew") {
        Some(Value::Object(c)) => c
            .iter()
            .filter(|(_, v)| v.is_object())
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect(),
        _ => Map::new(),
    };
    // As the Python sets it: a "crew" it had keeps its place (insert on an
    // existing key does), and removing "leader" keeps the others' order.
    st.insert("crew".to_string(), Value::Object(crew));
    if st.get("leader").is_some_and(|l| !l.is_object()) {
        st.shift_remove("leader");
    }
    match st.get_mut("recrew_pending") {
        Some(Value::Object(pend)) => pend.retain(|_, v| v.is_object()),
        Some(_) => {
            st.shift_remove("recrew_pending");
        }
        None => {}
    }
    Ok(st)
}

/// parse_base_mode(value): Some("show"/"run"), Some("") for off, None when
/// the value isn't one of them.
pub fn parse_base_mode(value: &Value) -> Option<&'static str> {
    match value {
        Value::Null | Value::Bool(false) => Some(""),
        Value::String(s) => match s.as_str() {
            "off" | "false" | "none" | "" => Some(""),
            "show" => Some("show"),
            "run" => Some("run"),
            _ => None,
        },
        _ => None,
    }
}

fn is_nonempty_str(v: &Value) -> bool {
    v.as_str().is_some_and(|s| !s.is_empty())
}

/// validate_config(cfg, path): cfg with its defaults set, or the first
/// problem in the Python's order and words.
pub fn validate_config(cfg: Value, path: &str) -> Result<Value> {
    let Value::Object(mut cfg) = cfg else {
        return Err(crew_err!("{} must hold a JSON object", path));
    };
    cfg.entry("version").or_insert(json!(1));
    cfg.entry("leader").or_insert(json!({"agent": "claude"}));
    if !cfg["leader"].is_object() {
        return Err(crew_err!("{}: \"leader\" must be an object", path));
    }
    cfg.entry("crew").or_insert(json!([]));
    let Some(crew) = cfg.get_mut("crew").and_then(Value::as_array_mut) else {
        return Err(crew_err!("{}: \"crew\" must be a list", path));
    };
    let mut seen = HashSet::new();
    for m in crew.iter_mut() {
        let name = m.get("name").and_then(Value::as_str).map(str::to_string);
        let Some(name) = name.filter(|n| name_ok(n) && !RESERVED_NAMES.contains(&n.as_str()))
        else {
            let shown = match m {
                Value::Object(o) => o.get("name").map_or("None".to_string(), repr),
                _ => "None".to_string(),
            };
            return Err(crew_err!(
                "{}: bad crew name {} (use a-z, 0-9, - and _; not {})",
                path,
                shown,
                RESERVED_NAMES.join(", ")
            ));
        };
        if !seen.insert(name.clone()) {
            return Err(crew_err!(
                "{}: crew name {} appears twice",
                path,
                str_repr(&name)
            ));
        }
        let obj = m
            .as_object_mut()
            .expect("a member with a name is an object");
        obj.entry("agent").or_insert(json!("claude"));
    }
    let leader = cfg["leader"].clone();
    let members: Vec<(String, Value)> = cfg["crew"]
        .as_array()
        .expect("checked above")
        .iter()
        .map(|m| {
            (
                format!("crew member {}", m["name"].as_str().unwrap_or_default()),
                m.clone(),
            )
        })
        .collect();
    let mut parts = vec![("leader".to_string(), leader)];
    parts.extend(members);
    let defaults = cfg.get("defaults").cloned().unwrap_or(json!({}));
    if !defaults.is_object() {
        return Err(crew_err!("{}: \"defaults\" must be an object", path));
    }
    parts.insert(0, ("defaults".to_string(), defaults));
    for (where_, d) in &parts {
        for key in SETTINGS {
            let value = d.get(key).unwrap_or(&Value::Null);
            if where_ == "defaults" && key == "model" {
                if let Value::Object(models) = value {
                    if models.values().all(is_nonempty_str) {
                        continue;
                    }
                    return Err(crew_err!(
                        "{}: defaults' \"model\" maps agents to model names",
                        path
                    ));
                }
            }
            if !value.is_null() && !is_nonempty_str(value) {
                return Err(crew_err!(
                    "{}: {}'s {} must be a non-empty string",
                    path,
                    where_,
                    str_repr(key)
                ));
            }
        }
    }
    if cfg.get("mcp").is_some_and(|v| !v.is_boolean()) {
        return Err(crew_err!(
            "{}: \"mcp\" is true or false (false: start agents without rex-crew's MCP tools)",
            path
        ));
    }
    let line = cfg.get("statusline").cloned().unwrap_or(json!({}));
    let Value::Object(line) = line else {
        return Err(crew_err!("{}: \"statusline\" must be an object", path));
    };
    if let Some(base) = line.get("base") {
        if parse_base_mode(base).is_none() {
            return Err(crew_err!(
                "{}: statusline's \"base\" is \"show\", \"run\" or false, not {}",
                path,
                repr(base)
            ));
        }
    }
    Ok(Value::Object(cfg))
}

/// A member field read as something other than what was written
/// (read_member_fields).
#[derive(Clone, Debug, PartialEq)]
pub struct ReadAs {
    /// "leader" or the member's name.
    pub who: String,
    pub key: &'static str,
    pub written: Value,
    pub read: Value,
}

/// role_text(value): a member's "role" as text; a list of strings joins
/// with spaces, anything else that isn't a string is no role.
pub fn role_text(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        Value::Array(a) if a.iter().all(Value::is_string) => a
            .iter()
            .filter_map(Value::as_str)
            .collect::<Vec<_>>()
            .join(" "),
        _ => String::new(),
    }
}

fn read_fields(
    who: String,
    d: &mut Map<String, Value>,
    state: &Map<String, Value>,
    read_as: &mut Vec<ReadAs>,
) {
    let agent = d.get("agent").cloned().unwrap_or(json!("claude"));
    if !is_nonempty_str(&agent) {
        let slot = if who == "leader" {
            state.get("leader")
        } else {
            state["crew"].get(&who)
        };
        let started = slot
            .and_then(|s| get_str(s, "agent"))
            .filter(|a| !a.is_empty());
        let read = json!(started.unwrap_or("claude"));
        d.insert("agent".to_string(), read.clone());
        read_as.push(ReadAs {
            who: who.clone(),
            key: "agent",
            written: agent,
            read,
        });
    }
    if who == "leader" {
        return;
    }
    if let Some(cwd) = d
        .get("cwd")
        .filter(|v| !v.is_null() && !v.is_string())
        .cloned()
    {
        d.insert("cwd".to_string(), Value::Null);
        read_as.push(ReadAs {
            who: who.clone(),
            key: "cwd",
            written: cwd,
            read: Value::Null,
        });
    }
    if let Some(role) = d
        .get("role")
        .filter(|v| !v.is_null() && !v.is_string())
        .cloned()
    {
        let read = json!(role_text(&role));
        d.insert("role".to_string(), read.clone());
        read_as.push(ReadAs {
            who,
            key: "role",
            written: role,
            read,
        });
    }
}

/// read_member_fields(cfg, state): the leader's and members' "agent", "cwd"
/// and "role" read so that one bad field never blocks messaging (the
/// leader, 2026-12-14). A bad "agent" reads as the agent its pane was
/// started with (else "claude"), a bad "cwd" as none (null), a "role" as
/// role_text(). Only starting that pane refuses (Project::check_startable).
/// Writing crew.json puts `written` back (Project::save_config).
pub fn read_member_fields(cfg: &mut Value, state: &Map<String, Value>) -> Vec<ReadAs> {
    let mut read_as = Vec::new();
    if let Some(Value::Object(leader)) = cfg.get_mut("leader") {
        read_fields("leader".to_string(), leader, state, &mut read_as);
    }
    if let Some(Value::Array(crew)) = cfg.get_mut("crew") {
        for m in crew.iter_mut().filter_map(Value::as_object_mut) {
            let name = m
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_string();
            read_fields(name, m, state, &mut read_as);
        }
    }
    read_as
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Kind {
    Repo,
    Home,
}

impl Kind {
    pub fn word(self) -> &'static str {
        match self {
            Kind::Repo => "repo",
            Kind::Home => "home",
        }
    }
}

/// class Project.
pub struct Project {
    pub config_path: String,
    pub definition_dir: String,
    pub kind: Kind,
    pub config: Value,
    pub root: String,
    pub name: String,
    pub state_path: String,
    pub state: Map<String, Value>,
    /// What read_member_fields() read differently from crew.json.
    pub read_as: Vec<ReadAs>,
}

impl Project {
    /// Project(config_path=path).
    pub fn load(config_path: &str) -> Result<Project> {
        let config_path = abspath(config_path);
        let definition_dir = dirname(&config_path);
        let kind = if basename(&definition_dir) == CONFIG_DIR {
            Kind::Repo
        } else {
            Kind::Home
        };
        if !is_file(&config_path) {
            return Err(crew_err!("{} is missing", config_path));
        }
        let mut config = validate_config(read_or_empty(&config_path)?, &config_path)?;
        let (root, name) = match kind {
            Kind::Repo => {
                let root = realpath(&dirname(&definition_dir));
                let name = match config.get("project") {
                    Some(p) if truthy(p) => match p.as_str() {
                        Some(s) => s.to_string(),
                        None => {
                            return Err(crew_err!("{}: bad project name {}", config_path, repr(p)))
                        }
                    },
                    _ => slugify(&basename(&root)),
                };
                (root, name)
            }
            Kind::Home => {
                let name = basename(&definition_dir);
                match config.get("project") {
                    None | Some(Value::Null) => {}
                    Some(Value::String(s)) if s.is_empty() || *s == name => {}
                    Some(p) => {
                        return Err(crew_err!(
                            "{}: \"project\" is {}, but a home crew is named after its folder ({})",
                            config_path,
                            repr(p),
                            str_repr(&name)
                        ))
                    }
                }
                let Some(root) = home_root(&config) else {
                    return Err(crew_err!(
                        "{}: a home crew needs \"root\", the directory it works in",
                        config_path
                    ));
                };
                (root, name)
            }
        };
        if !name_ok(&name) {
            return Err(crew_err!(
                "{}: bad project name {}",
                config_path,
                str_repr(&name)
            ));
        }
        let state_path = project_file(&name, ".json");
        let state = read_project_state(&state_path)?;
        let read_as = read_member_fields(&mut config, &state);
        Ok(Project {
            config_path,
            definition_dir,
            kind,
            config,
            root,
            name,
            state_path,
            state,
            read_as,
        })
    }

    /// The members' configs, in order.
    pub fn members(&self) -> &[Value] {
        self.config["crew"].as_array().map_or(&[], Vec::as_slice)
    }

    pub fn member(&self, name: &str) -> Option<&Value> {
        self.members()
            .iter()
            .find(|m| m["name"].as_str() == Some(name))
    }

    /// The runtime record of the leader or a member, if there is one.
    pub fn slot(&self, name: &str) -> Option<&Map<String, Value>> {
        let rec = if name == "leader" {
            self.state.get("leader")
        } else {
            self.state["crew"].get(name)
        };
        rec.and_then(Value::as_object)
    }

    /// project.slot(name) as the Python's makes one: the record is there
    /// from now on, empty and at the end when there was none.
    pub fn ensure_slot(&mut self, name: &str) {
        if name == "leader" {
            if !self.state.get("leader").is_some_and(Value::is_object) {
                self.state.insert("leader".to_string(), json!({}));
            }
        } else if let Some(Value::Object(crew)) = self.state.get_mut("crew") {
            // "crew" is an object: read_project_state() made it one.
            if !crew.get(name).is_some_and(Value::is_object) {
                crew.insert(name.to_string(), json!({}));
            }
        }
    }

    /// project.slot(name)[key] = value.
    pub fn set_slot(&mut self, name: &str, key: &str, value: Value) {
        self.ensure_slot(name);
        let rec = if name == "leader" {
            self.state.get_mut("leader")
        } else {
            self.state.get_mut("crew").and_then(|c| c.get_mut(name))
        };
        if let Some(Value::Object(rec)) = rec {
            rec.insert(key.to_string(), value);
        }
    }

    /// check_startable(names): the one-line error when the leader or a member
    /// about to be started in a pane has an "agent" or "cwd" that can't be
    /// used.
    pub fn check_startable(&self, names: &[&str]) -> Result<()> {
        for name in names {
            let Some(bad) = self
                .read_as
                .iter()
                .find(|r| r.who == *name && r.key != "role")
            else {
                continue;
            };
            let who = if *name == "leader" {
                "leader".to_string()
            } else {
                format!("crew member {}", name)
            };
            let need = if bad.key == "agent" {
                "a non-empty string"
            } else {
                "a string"
            };
            return Err(crew_err!(
                "{}: {}'s \"{}\" must be {}, not {}",
                self.config_path,
                who,
                bad.key,
                need,
                repr(&bad.written)
            ));
        }
        Ok(())
    }

    /// The leader's or a member's config, to read or to change a field that
    /// read_member_fields() doesn't read (set_field() for those it does).
    pub fn person_mut(&mut self, who: &str) -> Option<&mut Map<String, Value>> {
        let person = if who == "leader" {
            self.config.get_mut("leader")
        } else {
            let crew = self.config.get_mut("crew").and_then(Value::as_array_mut);
            crew.and_then(|c| c.iter_mut().find(|m| m["name"].as_str() == Some(who)))
        };
        person.and_then(Value::as_object_mut)
    }

    /// project.set_field(d, key, value): set a field of the leader or a
    /// member on purpose. save_config() writes this value, also when it is
    /// what a bad one was read as (`add dev --agent claude` is how a bad
    /// "agent" is repaired). Nothing happens for someone not in the crew.
    pub fn set_field(&mut self, who: &str, key: &str, value: Value) {
        self.read_as.retain(|r| !(r.who == who && r.key == key));
        if let Some(person) = self.person_mut(who) {
            person.insert(key.to_string(), value);
        }
    }

    /// project.save_config(): write crew.json. A member field that
    /// read_member_fields() read as something else is written as the user
    /// wrote it, unless a command has set it since: for each such field of
    /// someone still in the crew whose value is still what was read, what
    /// was written goes to the file. (The Python tells "still in the crew"
    /// by the dict itself; here it is the name, which no command gives to
    /// another member's dict.)
    pub fn save_config(&self) -> Result<()> {
        let mut config = self.config.clone();
        for field in &self.read_as {
            let person = if field.who == "leader" {
                config.get_mut("leader")
            } else {
                let crew = config.get_mut("crew").and_then(Value::as_array_mut);
                crew.and_then(|c| {
                    c.iter_mut()
                        .find(|m| m["name"].as_str() == Some(&field.who))
                })
            };
            if let Some(Value::Object(d)) = person {
                if d.get(field.key) == Some(&field.read) {
                    d.insert(field.key.to_string(), field.written.clone());
                }
            }
        }
        Ok(write_json(&self.config_path, &config)?)
    }

    /// project.save_state(): the state file, with the root and the time.
    pub fn save_state(&mut self) -> Result<()> {
        self.state.insert("root".to_string(), json!(self.root));
        self.state
            .insert("updated_at".to_string(), json!(now_iso()));
        Ok(write_json(
            &self.state_path,
            &Value::Object(self.state.clone()),
        )?)
    }

    /// `with project.lock():` the project's lock (L), held until the guard
    /// goes: flock on state_home()/projects/NAME.lock, opened as the Python
    /// opens it ("w"), so the two sides exclude each other. The state is
    /// read again once the lock is ours: another process may have changed
    /// it while we waited. The mailbox's lock (M) may be taken inside it,
    /// never the other way around.
    pub fn lock(&mut self) -> Result<Locked<'_>> {
        self.try_lock().map_err(CrewError::from)
    }

    /// lock(), for a caller that tells the Python's OSErrors (File, Flock:
    /// the lock file can't be made or locked here, as in an agent's
    /// sandbox) from its CrewError (State).
    pub fn try_lock(&mut self) -> std::result::Result<Locked<'_>, NoLock> {
        let path = project_file(&self.name, ".lock");
        makedirs_named(&dirname(&path)).map_err(NoLock::File)?;
        let file = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .open(&path)
            .map_err(|err| NoLock::File(FsError { path, err }))?;
        file.lock().map_err(NoLock::Flock)?;
        // A state that can't be read: the file closes, and the lock goes.
        self.state = read_project_state(&self.state_path).map_err(NoLock::State)?;
        Ok(Locked {
            project: self,
            file,
        })
    }

    /// "home crew, PATH" or "repo crew, PATH".
    pub fn where_(&self) -> String {
        format!("{} crew, {}", self.kind.word(), self.config_path)
    }

    /// What `-p` takes to find exactly this crew.
    pub fn selector(&self) -> &str {
        match self.kind {
            Kind::Repo => &self.root,
            Kind::Home => &self.definition_dir,
        }
    }
}

/// Why the project's lock isn't ours.
pub enum NoLock {
    /// The lock file can't be made or opened: the Python's OSError.
    File(FsError),
    /// fcntl.flock's own OSError, which names no file.
    Flock(std::io::Error),
    /// The state under the lock can't be read: a CrewError.
    State(CrewError),
}

impl From<NoLock> for CrewError {
    fn from(e: NoLock) -> Self {
        match e {
            NoLock::File(e) => e.into(),
            // The line is the reason alone.
            NoLock::Flock(e) => CrewError(strerror(&e)),
            NoLock::State(e) => e,
        }
    }
}

/// A project whose lock (L) this process holds: what `with project.lock():`
/// runs in. It stands for the project (Deref), and lets the lock go when
/// dropped. Taking the lock borrows the project, so a second lock() on it
/// can't be written while this one lives: flock on a second open of the
/// file would wait forever (the Python keeps a lock_held flag for that).
/// What must run under the lock takes a `&mut Locked`.
pub struct Locked<'a> {
    project: &'a mut Project,
    file: File,
}

impl std::ops::Deref for Locked<'_> {
    type Target = Project;
    fn deref(&self) -> &Project {
        self.project
    }
}

impl std::ops::DerefMut for Locked<'_> {
    fn deref_mut(&mut self) -> &mut Project {
        self.project
    }
}

impl Drop for Locked<'_> {
    fn drop(&mut self) {
        let _ = self.file.unlock(); // closing it would do the same
    }
}

pub fn no_such_project(name: &str) -> CrewError {
    crew_err!(
        "no project named {}; run `rex-crew projects` to list them",
        str_repr(name)
    )
}

/// project_known(name): a home crew, or in the registry.
pub fn project_known(name: &str) -> Result<bool> {
    if name_ok(name) && is_file(&home_config_path(name)) {
        return Ok(true);
    }
    Ok(load_registry()?.contains_key(name))
}

pub fn load_project_by_name(name: &str) -> Result<Project> {
    load_project_by_name_from(&load_registry()?, name)
}

/// load_project_by_name() for a caller that has the registry already
/// (statusline_identity reads it to trust the environment's identity).
pub fn load_project_by_name_from(reg: &Map<String, Value>, name: &str) -> Result<Project> {
    if name_ok(name) && is_file(&home_config_path(name)) {
        return Project::load(&home_config_path(name));
    }
    // `if not entry`: an entry with nothing in it (its "root" and "config"
    // weren't strings, and load_registry() left them out) is no project.
    let Some(entry) = reg.get(name).filter(|e| truthy(e)) else {
        return Err(no_such_project(name));
    };
    match registered_config(entry) {
        Some(path) => Project::load(&path),
        None => {
            let missing = match get_str(entry, "config").filter(|c| !c.is_empty()) {
                Some(c) => c.to_string(),
                None => repo_config_path(
                    get_str(entry, "root")
                        .filter(|r| !r.is_empty())
                        .unwrap_or("?"),
                ),
            };
            Err(crew_err!(
                "project {}: {} is missing",
                str_repr(name),
                missing
            ))
        }
    }
}

/// is_within(path, root), both resolved.
pub fn is_within(path: &str, root: &str) -> bool {
    let (path, root) = (realpath(path), realpath(root));
    path == root || path.starts_with(&format!("{}/", root.trim_end_matches('/')))
}

/// crews_dir_name(path): Outside (False), or the crew name the path is
/// under (None for the crews folder itself or a name that can't be one).
#[derive(Debug, PartialEq)]
pub enum InCrewsDir {
    Outside,
    Inside(Option<String>),
}

pub fn crews_dir_name(path: &str) -> InCrewsDir {
    let crews = realpath(&crews_dir());
    let real = realpath(&abspath(path));
    let prefix = format!("{}/", crews.trim_end_matches('/'));
    if real != crews && !real.starts_with(&prefix) {
        return InCrewsDir::Outside;
    }
    let rest = if real == crews {
        ""
    } else {
        &real[prefix.len()..]
    };
    let name = rest.split('/').next().unwrap_or("");
    InCrewsDir::Inside(Some(name.to_string()).filter(|n| name_ok(n)))
}

/// project_in_crews_dir(path): the crew a path inside the crews folder
/// stands for, never walking up out of it.
pub fn project_in_crews_dir(path: &str) -> Result<Project> {
    let InCrewsDir::Inside(Some(name)) = crews_dir_name(path) else {
        return Err(crew_err!(
            "{} is inside the home crews folder ({}) but names no crew",
            path,
            crews_dir()
        ));
    };
    load_project_by_name(&name).map_err(|e| {
        crew_err!(
            "{}: the home crew {} is gone, and {}",
            path,
            str_repr(&name),
            e
        )
    })
}

static WARNED: Mutex<Vec<String>> = Mutex::new(Vec::new());

/// warn_once(text): "rex-crew: warning: TEXT" on stderr, once a process.
pub fn warn_once(text: &str) {
    let mut warned = WARNED.lock().unwrap_or_else(|e| e.into_inner());
    if !warned.iter().any(|w| w == text) {
        warned.push(text.to_string());
        crate::out::eprint(&format!("rex-crew: warning: {}\n", text));
    }
}

/// find_crew_config(start): the crew.json that governs directory start.
pub fn find_crew_config(start: &str) -> Result<Option<String>> {
    let mut path = realpath(start);
    let homes = home_crews();
    loop {
        let here: Vec<&String> = homes
            .iter()
            .filter(|(_, h)| h.root.as_deref() == Some(path.as_str()))
            .map(|(n, _)| n)
            .collect();
        let repo = repo_config_path(&path);
        if is_file(&repo) {
            if !here.is_empty() {
                warn_once(&format!(
                    "{} has a repo crew and the home crew {} for the same directory; using the \
                     repo crew (run `rex-crew move --to-home` or remove one)",
                    path,
                    join_names(&here)
                ));
            }
            return Ok(Some(repo));
        }
        if here.len() == 1 {
            return Ok(Some(homes[here[0]].config_path.clone()));
        }
        if here.len() > 1 {
            return Err(crew_err!(
                "the home crews {} all work in {}; pass -p NAME to pick one",
                join_names(&here),
                path
            ));
        }
        let parent = dirname(&path);
        if parent == path {
            return Ok(None);
        }
        path = parent;
    }
}

fn join_names(names: &[&String]) -> String {
    names
        .iter()
        .map(|n| n.as_str())
        .collect::<Vec<_>>()
        .join(", ")
}

pub fn no_crew_message(path: &str) -> String {
    format!(
        "no crew for {}: no {}/{} in or above it, and no home crew ({}) whose \"root\" is it or a \
         directory above it",
        path,
        CONFIG_DIR,
        CONFIG_FILE,
        crews_dir()
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    /// tests/fixtures/pure/NAME.json (once checked against the Python too).
    fn pure_fixture(name: &str) -> Value {
        let path = format!(
            "{}/../tests/fixtures/pure/{}.json",
            env!("CARGO_MANIFEST_DIR"),
            name
        );
        serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
    }

    #[test]
    fn slugify_fixture() {
        let fx = pure_fixture("slugify");
        for case in fx["cases"].as_array().unwrap() {
            let got = slugify(case["args"][0].as_str().unwrap());
            assert_eq!(got, case["want"].as_str().unwrap(), "{}", case["name"]);
        }
    }

    #[test]
    fn names_as_name_re_reads_them() {
        for ok in ["a", "dev", "0x", "a-b_c", "dev\n", &"a".repeat(32)] {
            assert!(name_ok(ok), "{:?}", ok);
        }
        for bad in [
            "",
            "-a",
            "_a",
            "Dev",
            "a b",
            "dev\n\n",
            "\ndev",
            "dé",
            &"a".repeat(33),
        ] {
            assert!(!name_ok(bad), "{:?}", bad);
        }
    }

    #[test]
    fn slugs() {
        assert_eq!(slugify("My Repo!"), "my-repo");
        assert_eq!(slugify("--__"), "project");
        assert_eq!(slugify("Ünïcode Ok"), "n-code-ok");
        assert_eq!(slugify("a__b"), "a__b");
        assert_eq!(slugify(&"x".repeat(40)).len(), 32);
        assert_eq!(slugify("\u{212a}elvin"), "kelvin"); // the Kelvin sign lowercases to k
    }

    #[test]
    fn base_modes() {
        for (v, want) in [
            ("null", Some("")),
            ("false", Some("")),
            ("\"off\"", Some("")),
            ("\"\"", Some("")),
            ("\"show\"", Some("show")),
            ("\"run\"", Some("run")),
            ("true", None),
            ("0", None),
            ("\"Show\"", None),
            ("[]", None),
        ] {
            assert_eq!(
                parse_base_mode(&serde_json::from_str(v).unwrap()),
                want,
                "{}",
                v
            );
        }
    }

    fn check(cfg: &str) -> std::result::Result<Value, String> {
        validate_config(serde_json::from_str(cfg).unwrap(), "P").map_err(|e| e.0)
    }

    #[test]
    fn validation_in_the_pythons_order_and_words() {
        let ok = check(r#"{"crew": [{"name": "dev"}]}"#).unwrap();
        assert_eq!(
            serde_json::to_string(&ok).unwrap(),
            r#"{"crew":[{"name":"dev","agent":"claude"}],"version":1,"leader":{"agent":"claude"}}"#
        );
        for (cfg, err) in [
            ("[1]", "P must hold a JSON object"),
            (r#"{"leader": null}"#, r#"P: "leader" must be an object"#),
            (r#"{"crew": {}}"#, r#"P: "crew" must be a list"#),
            (
                r#"{"crew": [5]}"#,
                "P: bad crew name None (use a-z, 0-9, - and _; not all, crew, leader, user)",
            ),
            (
                r#"{"crew": [{"name": 5}]}"#,
                "P: bad crew name 5 (use a-z, 0-9, - and _; not all, crew, leader, user)",
            ),
            (
                r#"{"crew": [{"name": "user"}]}"#,
                "P: bad crew name 'user' (use a-z, 0-9, - and _; not all, crew, leader, user)",
            ),
            (
                r#"{"crew": [{"name": "a"}, {"name": "a"}]}"#,
                "P: crew name 'a' appears twice",
            ),
            (r#"{"defaults": []}"#, r#"P: "defaults" must be an object"#),
            (
                r#"{"mcp": "no"}"#,
                r#"P: "mcp" is true or false (false: start agents without rex-crew's MCP tools)"#,
            ),
            (
                r#"{"defaults": {"model": {"claude": ""}}}"#,
                r#"P: defaults' "model" maps agents to model names"#,
            ),
            (
                r#"{"defaults": {"effort": 3}}"#,
                "P: defaults's 'effort' must be a non-empty string",
            ),
            (
                r#"{"leader": {"model": ""}}"#,
                "P: leader's 'model' must be a non-empty string",
            ),
            (
                r#"{"statusline": null}"#,
                r#"P: "statusline" must be an object"#,
            ),
            (
                r#"{"statusline": {"base": "on"}}"#,
                r#"P: statusline's "base" is "show", "run" or false, not 'on'"#,
            ),
        ] {
            assert_eq!(check(cfg).unwrap_err(), err, "{}", cfg);
        }
        assert!(check(
            r#"{"defaults": {"model": {"claude": "opus"}}, "statusline": {"base": false}}"#
        )
        .is_ok());
    }

    #[test]
    fn bad_member_fields_read_leniently() {
        let mut cfg = check(
            r#"{"leader": {"agent": null}, "crew": [
                {"name": "a", "agent": 5, "role": ["x", "y"], "cwd": 3},
                {"name": "b", "agent": "", "role": 7},
                {"name": "c", "role": "ok", "cwd": null}]}"#,
        )
        .unwrap();
        let state =
            serde_json::from_str::<Value>(r#"{"crew": {"b": {"agent": "codex"}}}"#).unwrap();
        let read_as = read_member_fields(&mut cfg, state.as_object().unwrap());
        let got: Vec<String> = read_as
            .iter()
            .map(|r| format!("{} {} {} {}", r.who, r.key, r.written, r.read))
            .collect();
        assert_eq!(
            got,
            [
                "leader agent null \"claude\"",
                "a agent 5 \"claude\"",
                "a cwd 3 null",
                "a role [\"x\",\"y\"] \"x y\"",
                "b agent \"\" \"codex\"",
                "b role 7 \"\"",
            ]
        );
        assert_eq!(cfg["crew"][0]["role"], "x y");
        assert_eq!(cfg["crew"][2]["role"], "ok");
    }
}
