//! Who the caller is: identify_block(), env_identity(),
//! identity_state_readable(), resolve_project(), caller_identity() and
//! statusline_identity(), as bin/rex-crew decides them.

use crate::crew_err;
use crate::error::Result;
use crate::paths::{cwd, is_dir, is_file, join, state_home, var_set};
use crate::project::{
    crews_dir_name, find_crew_config, home_config_path, load_project_by_name,
    load_project_by_name_from, load_registry, no_crew_message, project_file, project_in_crews_dir,
    read_project_state, registry_path, InCrewsDir, Project,
};
use serde_json::Value;

/// A record's "block_id" is block.
fn holds(rec: &Value, block: &str) -> bool {
    rec.get("block_id").and_then(Value::as_str) == Some(block)
}

/// identify_block(block): (project, name) of the pane, from every
/// registered project's state; None for an empty block or no match.
pub fn identify_block(block: Option<&str>) -> Result<Option<(String, String)>> {
    let Some(block) = block.filter(|b| !b.is_empty()) else {
        return Ok(None);
    };
    let mut names: Vec<String> = load_registry()?.keys().cloned().collect();
    names.sort();
    for name in names {
        let state = read_project_state(&project_file(&name, ".json"))?;
        if state.get("leader").is_some_and(|l| holds(l, block)) {
            return Ok(Some((name, "leader".to_string())));
        }
        if let Some(Value::Object(crew)) = state.get("crew") {
            if let Some((member, _)) = crew.iter().find(|(_, rec)| holds(rec, block)) {
                return Ok(Some((name, member.clone())));
            }
        }
    }
    Ok(None)
}

/// identity_state_readable(): false when identify_block() couldn't read
/// what it needs for a reason other than its not being there yet.
pub fn identity_state_readable() -> bool {
    fn readable(path: &str, folder: bool) -> bool {
        let found = if folder {
            std::fs::read_dir(path).map(|_| ())
        } else {
            // open(path, "rb"): a folder is EISDIR there, which File::open
            // allows.
            std::fs::File::open(path).and_then(|f| {
                if f.metadata()?.is_dir() {
                    Err(std::io::Error::from_raw_os_error(libc::EISDIR))
                } else {
                    Ok(())
                }
            })
        };
        match found {
            Ok(()) => true,
            Err(e) => e.kind() == std::io::ErrorKind::NotFound,
        }
    }
    if !readable(&registry_path(), false) || !readable(&join(&state_home(), "projects"), true) {
        return false;
    }
    let Ok(reg) = load_registry() else {
        return false;
    };
    reg.keys()
        .all(|n| readable(&project_file(n, ".json"), false))
}

/// env_identity(): (project, name or None) from REX_CREW_PROJECT and
/// REX_CREW_NAME when they can be trusted.
pub fn env_identity() -> Result<Option<(String, Option<String>)>> {
    let Some(project) = var_set("REX_CREW_PROJECT") else {
        return Ok(None);
    };
    let name = var_set("REX_CREW_NAME");
    if let Some(block) = var_set("REX_BLOCK") {
        let ident = identify_block(Some(&block))?;
        if ident.is_none() && !identity_state_readable() {
            return Ok(Some((project, name)));
        }
        match ident {
            None => return Ok(None),
            Some((p, n)) if p != project || name.as_ref().is_some_and(|name| *name != n) => {
                return Ok(None)
            }
            _ => {}
        }
    }
    Ok(Some((project, name)))
}

/// resolve_project(explicit): from -p, the caller's pane, or the directory.
pub fn resolve_project(explicit: Option<&str>) -> Result<Project> {
    if let Some(explicit) = explicit.filter(|e| !e.is_empty()) {
        if is_dir(explicit) || explicit.contains('/') {
            if crews_dir_name(explicit) != InCrewsDir::Outside {
                return project_in_crews_dir(explicit);
            }
            return match find_crew_config(explicit)? {
                Some(path) => Project::load(&path),
                None => Err(crew_err!("{}", no_crew_message(explicit))),
            };
        }
        return load_project_by_name(explicit);
    }
    if let Some((name, _)) = identify_block(var_set("REX_BLOCK").as_deref())? {
        return load_project_by_name(&name);
    }
    let env_project = env_identity()?.map(|(p, _)| p);
    let known_env = match &env_project {
        Some(p) => load_registry()?.contains_key(p) || is_file(&home_config_path(p)),
        None => false,
    };
    let here = cwd();
    if crews_dir_name(&here) != InCrewsDir::Outside {
        return match project_in_crews_dir(&here) {
            Ok(p) => Ok(p),
            Err(_) if known_env => load_project_by_name(env_project.as_deref().unwrap_or_default()),
            Err(e) => Err(e),
        };
    }
    if let Some(path) = find_crew_config(&here)? {
        return Project::load(&path);
    }
    if known_env {
        return load_project_by_name(env_project.as_deref().unwrap_or_default());
    }
    Err(crew_err!(
        "no rex-crew project here: run `rex-crew init` in the directory the crew works in, or pass \
         --project NAME"
    ))
}

/// caller_identity(project): "leader", a member's name, or "user".
pub fn caller_identity(project: &Project) -> Result<String> {
    if let Some(block) = var_set("REX_BLOCK") {
        if project
            .slot("leader")
            .is_some_and(|l| l.get("block_id").and_then(Value::as_str) == Some(&block))
        {
            return Ok("leader".to_string());
        }
        if let Some(Value::Object(crew)) = project.state.get("crew") {
            if let Some((name, _)) = crew.iter().find(|(_, rec)| holds(rec, &block)) {
                return Ok(name.clone());
            }
        }
    }
    if let Some((p, Some(name))) = env_identity()? {
        if p == project.name {
            return Ok(name);
        }
    }
    Ok("user".to_string())
}

/// pane_identity(): (project, member) of the crew pane this runs in, from
/// the pane (REX_BLOCK) or the environment when it can be trusted; None
/// outside a crew pane, or when the environment names no member.
pub fn pane_identity() -> Result<Option<(String, String)>> {
    if let Some(found) = identify_block(var_set("REX_BLOCK").as_deref())? {
        return Ok(Some(found));
    }
    Ok(env_identity()?.and_then(|(project, name)| name.map(|name| (project, name))))
}

/// From an agent's crew pane, a message goes to its own crew and as itself:
/// another crew couldn't tell who sent it (it would be filed as "user",
/// which a leader takes as the user's word), and a --from of another name
/// would speak for someone else. Outside a crew pane (the user's own shell,
/// a Rex action), or in a plain-shell pane (the user typing there), anything
/// goes, as before.
pub fn check_sender(project: &Project, sender: &str, what: &str) -> Result<()> {
    let Some((mine, me)) = pane_identity()? else {
        return Ok(());
    };
    // The pane's own crew, to see whether it is a plain shell; one that
    // can't be read keeps the checks.
    let loaded;
    let own = if mine == project.name {
        Some(project)
    } else {
        loaded = crate::project::load_project_by_name(&mine).ok();
        loaded.as_ref()
    };
    if own.is_some_and(|own| crate::msglog::is_plain_shell(own, &me).unwrap_or(false)) {
        return Ok(());
    }
    if mine != project.name {
        return Err(crew_err!(
            "{} goes to your own crew: this pane is {} of {}, not of {}",
            what,
            me,
            mine,
            project.name
        ));
    }
    if !sender.is_empty() && sender != me {
        return Err(crew_err!(
            "--from {}: this pane is {} of {}; leave --from out or give your own name",
            sender,
            me,
            mine
        ));
    }
    Ok(())
}

/// statusline_identity(args): (project, member name) of the pane the status
/// line is drawn in, or None.
pub fn statusline_identity(
    project: Option<&str>,
    name: Option<&str>,
) -> Result<Option<(Project, String)>> {
    let name = name.filter(|n| !n.is_empty());
    let (project, who) = match project.filter(|p| !p.is_empty()) {
        Some(explicit) => {
            let project = resolve_project(Some(explicit))?;
            let who = match name {
                Some(n) => n.to_string(),
                None => caller_identity(&project)?,
            };
            (project, who)
        }
        None => {
            let (project, who) =
                if let Some((p, n)) = identify_block(var_set("REX_BLOCK").as_deref())? {
                    (load_project_by_name(&p)?, n)
                } else {
                    match env_identity()? {
                        Some((p, Some(n))) => {
                            // The registry is read once: it says whether the
                            // environment's identity can be trusted, and it
                            // is what load_project_by_name() would read next.
                            let reg = load_registry()?;
                            if !reg.contains_key(&p) {
                                return Ok(None);
                            }
                            (load_project_by_name_from(&reg, &p)?, n)
                        }
                        _ => return Ok(None),
                    }
                };
            (project, name.map_or(who, str::to_string))
        }
    };
    if who != "leader" && project.member(&who).is_none() {
        return Ok(None);
    }
    Ok(Some((project, who)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mail::{read_snapshot, unread_mail_count};
    use crate::paths::realpath;
    use std::env;
    use std::fs;

    fn write(path: &str, text: &str) {
        fs::create_dir_all(crate::paths::dirname(path)).unwrap();
        fs::write(path, text).unwrap();
    }

    /// The only test that sets the environment (tests share it): a home
    /// crew and a repo crew in a temporary home, looked up every way.
    #[test]
    fn crews_panes_and_mail_in_a_temp_home() {
        let base = realpath(
            &env::temp_dir()
                .join(format!("rex-crew-ident-{}", std::process::id()))
                .to_string_lossy(),
        );
        let _ = fs::remove_dir_all(&base);
        let (state, config) = (join(&base, "state"), join(&base, "config"));
        let (work, repo) = (join(&base, "work"), join(&base, "repo"));
        fs::create_dir_all(join(&work, "sub")).unwrap();
        env::set_var("REX_CREW_HOME", &state);
        env::set_var("REX_CREW_CONFIG_HOME", &config);
        for v in ["REX_BLOCK", "REX_CREW_PROJECT", "REX_CREW_NAME"] {
            env::remove_var(v);
        }
        write(
            &join(&config, "crews/demo/crew.json"),
            &format!(r#"{{"root": " {} ", "crew": [{{"name": "dev"}}]}}"#, work),
        );
        write(
            &join(&repo, ".rex-crew/crew.json"),
            r#"{"project": "repo", "crew": [{"name": "rev"}]}"#,
        );
        write(
            &join(&state, "projects.json"),
            &format!(
                r#"{{"repo": {{"root": "{}", "config": 5}}, "junk": 1}}"#,
                repo
            ),
        );
        write(
            &join(&state, "projects/demo.json"),
            r#"{"crew": {"dev": {"block_id": "block:d"}}}"#,
        );
        write(
            &join(&state, "projects/repo.json"),
            r#"{"leader": {"block_id": "block:l"}, "crew": []}"#,
        );

        // By name, by path, from the directory.
        assert_eq!(load_project_by_name("demo").unwrap().root, work);
        assert_eq!(resolve_project(Some("repo")).unwrap().root, repo);
        assert_eq!(
            resolve_project(Some(&join(&work, "sub"))).unwrap().name,
            "demo"
        );
        assert_eq!(
            resolve_project(Some(&join(&config, "crews/demo")))
                .unwrap()
                .name,
            "demo"
        );
        assert_eq!(
            resolve_project(Some("nope")).err().unwrap().0,
            "no project named 'nope'; run `rex-crew projects` to list them"
        );
        // Panes: demo isn't registered, so only the repo crew's are known.
        assert_eq!(
            identify_block(Some("block:l")).unwrap(),
            Some(("repo".into(), "leader".into()))
        );
        assert_eq!(identify_block(Some("block:d")).unwrap(), None);
        env::set_var("REX_CREW_PROJECT", "repo");
        env::set_var("REX_CREW_NAME", "rev");
        assert_eq!(
            env_identity().unwrap(),
            Some(("repo".into(), Some("rev".into())))
        );
        let (p, who) = statusline_identity(None, None).unwrap().unwrap();
        assert_eq!((p.name.as_str(), who.as_str()), ("repo", "rev"));
        env::set_var("REX_BLOCK", "block:l"); // the leader's pane: the env doesn't count
        assert_eq!(env_identity().unwrap(), None);
        let (p, who) = statusline_identity(None, None).unwrap().unwrap();
        assert_eq!((p.name.as_str(), who.as_str()), ("repo", "leader"));
        assert!(statusline_identity(None, Some("ghost")).unwrap().is_none());
        // Mail and the snapshot.
        write(
            &join(&state, "projects/repo.mail.jsonl"),
            "{\"seq\": 1}\n{\"seq\": 2}\n{\"seq\": 3}\n{\"seq\": 4",
        );
        write(
            &join(&state, "projects/repo.mail.json"),
            r#"{"upto": 1, "extra": [3, "x"]}"#,
        );
        assert_eq!(unread_mail_count(&p).unwrap(), 1);
        write(
            &join(&state, "projects/repo.status.json"),
            &format!(r#"{{"time": "{}"}}"#, crate::timefmt::wall()),
        );
        assert!(read_snapshot(&p).is_some());
        write(&join(&state, "projects/repo.status.json"), r#"{"time": 5}"#);
        assert!(read_snapshot(&p).is_none());
        // A bad registry is an error where the Python raises one.
        write(&join(&state, "projects.json"), "{nope");
        assert!(identify_block(Some("block:l"))
            .err()
            .unwrap()
            .0
            .ends_with("projects.json is not valid JSON: key must be a string at line 1 column 2"));
        assert!(!identity_state_readable());
        for v in [
            "REX_BLOCK",
            "REX_CREW_PROJECT",
            "REX_CREW_NAME",
            "REX_CREW_HOME",
            "REX_CREW_CONFIG_HOME",
        ] {
            env::remove_var(v);
        }
        fs::remove_dir_all(&base).unwrap();
    }
}
