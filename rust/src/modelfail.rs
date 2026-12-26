//! A model an agent couldn't start with. Neither Claude Code nor Codex exits
//! on a model it can't use: each starts, fails its first turn and waits at
//! its prompt, which Rex reports as the state "error" (Claude Code with the
//! text as its message; Codex with none, the text only on its screen). The
//! texts were seen on real agents (tests/fixtures/vt/4[0-3]-*.vt, Claude
//! Code 2.1.358 and Codex 0.180.0); a few more likely ones are extras, for
//! an agent's own message only.

use serde_json::{json, Value};

use crate::agents::{cli, name_of};
use crate::error::Result;
use crate::project::Project;
use crate::recrew::recrew_restart;
use crate::rex::{Rex, World};
use crate::rows::Row;
use crate::start::{failed_model, shell_join};
use crate::timefmt::now_iso;

/// What an agent says about a model it can't use, as seen on real agents:
/// Claude Code's "There's an issue with the selected model (X). It may not
/// exist or you may not have access to it.", Codex's 400 with
/// "code":"model_not_found" and "The 'X' model is not supported when using
/// Codex with a ChatGPT account", and its start warning "Your ChatGPT model
/// list doesn't include `X`". The only ones a screen is checked for, and
/// only near the model's name: a screen holds anything (tool output, a
/// status line naming the model).
pub const SEEN: [&str; 4] = [
    "issue with the selected model",
    "model_not_found",
    "model is not supported",
    "model list doesn't include",
];

/// More likely wordings, for an agent's own message only.
pub const EXTRAS: [&str; 5] = [
    "not_found_error",
    "does not exist",
    "invalid model",
    "unknown model",
    "model not found",
];

/// How near (in squeezed characters) a screen's pattern and the model's
/// name have to be: one error, not one screen.
const NEAR: usize = 200;

/// The text of a screen or message, for matching: escape sequences out
/// (CSI and OSC; a VT screen moves the cursor where text has spaces),
/// every whitespace out (lines wrap anywhere), lowercase.
fn squeezed(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        if c != '\x1b' {
            if !c.is_whitespace() {
                out.extend(c.to_lowercase());
            }
            continue;
        }
        match chars.next() {
            Some('[') => {
                // CSI: parameters, then one final letter (or ~, @...).
                for c in chars.by_ref() {
                    if ('\x40'..='\x7e').contains(&c) {
                        break;
                    }
                }
            }
            Some(']') => {
                // OSC: up to BEL or ESC \.
                while let Some(c) = chars.next() {
                    if c == '\x07' {
                        break;
                    }
                    if c == '\x1b' && chars.peek() == Some(&'\\') {
                        chars.next();
                        break;
                    }
                }
            }
            _ => {}
        }
    }
    out
}

/// The names a model goes by in an error: as set, and without the "[1m]"
/// of an alias (the error may name what it resolved to).
fn names(model: &str) -> Vec<String> {
    let mut out = vec![squeezed(model)];
    if let Some(bare) = model.strip_suffix("[1m]") {
        out.push(squeezed(bare));
    }
    out.retain(|n| !n.is_empty());
    out
}

/// model_error(msg, model): the text by which an agent's own message (Rex's
/// program status) says it can't use `model`: a seen one or an extra, with
/// the model's name in the message too. None when it doesn't say so.
pub fn model_error(msg: &str, model: &str) -> Option<&'static str> {
    let text = squeezed(msg);
    if !names(model).iter().any(|n| text.contains(n.as_str())) {
        return None;
    }
    let mut known = SEEN.iter().chain(EXTRAS.iter()).copied();
    known.find(|p| text.contains(&squeezed(p)))
}

/// screen_model_error(vt, model): whether a screen (escape sequences) shows
/// that the agent can't use `model`: a seen text with the model's name
/// within NEAR characters of it.
pub fn screen_model_error(vt: &str, model: &str) -> bool {
    let text = squeezed(vt);
    let names = names(model);
    SEEN.iter().any(|p| {
        let p = squeezed(p);
        text.match_indices(p.as_str()).any(|(at, _)| {
            let lo = floor(&text, at.saturating_sub(NEAR));
            let hi = floor(&text, (at + p.len() + NEAR).min(text.len()));
            names.iter().any(|n| text[lo..hi].contains(n.as_str()))
        })
    })
}

/// The nearest char boundary at or below `at`.
fn floor(text: &str, mut at: usize) -> usize {
    while !text.is_char_boundary(at) {
        at -= 1;
    }
    at
}

/// check_failed_models(rex, project, world, rows): the relay's look, each
/// tick, at the members in the state "error" (never the leader): one whose
/// agent says it can't use the model it was started with (its message, else
/// its screen) is marked model_failed and restarted once without it, as its
/// failed start was (resumed, or a new session). What to tell the leader.
pub fn check_failed_models(
    rex: &Rex,
    project: &mut Project,
    world: &World,
    rows: &[Row],
) -> Result<Vec<String>> {
    let mut picked = Vec::new();
    for row in rows {
        let name = row.get("name").and_then(Value::as_str).unwrap_or("");
        if name == "leader" || row.get("state").and_then(Value::as_str) != Some("error") {
            continue;
        }
        let slot = project.slot(name);
        let field = |key: &str| {
            slot.and_then(|s| s.get(key))
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string()
        };
        let model = slot
            .and_then(|s| s.get("launched"))
            .and_then(|l| l.get("model"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if model.is_empty() || failed_model(project, name).as_deref() == Some(model.as_str()) {
            continue;
        }
        // Its own message when it has one (Claude Code); the screen only
        // when it says nothing (Codex). Only the text that matched is passed
        // on, never the message: this goes to the log and the mailbox, and a
        // message can hold a command.
        let msg = row.get("msg").and_then(Value::as_str).unwrap_or("").trim();
        let said = if !msg.is_empty() {
            model_error(msg, &model).map(|p| format!("\"{}\"", p))
        } else {
            match rex.screen_vt(&field("block_id"))? {
                Some(vt) if screen_model_error(&vt, &model) => Some("on its screen".to_string()),
                _ => None,
            }
        };
        if let Some(said) = said {
            picked.push((name.to_string(), model, said));
        }
    }
    let mut tell = Vec::new();
    if picked.is_empty() {
        return Ok(tell);
    }
    let mut locked = project.lock()?;
    for (name, model, said) in picked {
        let Some(member) = locked.member(&name).cloned() else {
            continue;
        };
        let fresh = locked
            .slot(&name)
            .and_then(|s| s.get("started_fresh"))
            .and_then(Value::as_bool)
            .unwrap_or(false);
        locked.set_slot(
            &name,
            "model_failed",
            json!({"model": model, "at": now_iso()}),
        );
        let how = if fresh {
            "a new session"
        } else {
            "its session resumed"
        };
        let fix = format!(
            "Fix the setting with `{} set model MODEL --for {}` (\"default\" clears it; the \
             same model again tries it once more), then restart it.",
            cli(&locked),
            name
        );
        tell.push(
            match recrew_restart(rex, &mut locked, world, &member, fresh, None) {
                Ok(argv) => format!(
                    "{}'s agent couldn't use model {} ({}). rex-crew restarted it without it, on \
                 the agent's own default, {}: {}. {}",
                    name_of(&member),
                    model,
                    said,
                    how,
                    argv.map_or_else(|| "(shell)".to_string(), |a| shell_join(&a)),
                    fix
                ),
                Err(e) => format!(
                    "{}'s agent couldn't use model {} ({}), and restarting it without it failed: \
                 {}. {}",
                    name, model, said, e, fix
                ),
            },
        );
    }
    locked.save_state()?;
    Ok(tell)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixtures() -> String {
        format!("{}/../tests/fixtures", env!("CARGO_MANIFEST_DIR"))
    }

    #[test]
    fn model_error_fixture() {
        let path = format!("{}/pure/model_error.json", fixtures());
        let fixture: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        for case in fixture["cases"].as_array().unwrap() {
            let model = case["model"].as_str().unwrap();
            let got = match (case["screen"].as_str(), case["text"].as_str()) {
                (Some(name), _) => screen_model_error(
                    &std::fs::read_to_string(format!("{}/vt/{}", fixtures(), name)).unwrap(),
                    model,
                ),
                (None, Some(text)) if case["as"] == "screen" => screen_model_error(text, model),
                (None, Some(text)) => model_error(text, model).is_some(),
                _ => panic!("{}", case["name"]),
            };
            assert_eq!(got, case["want"].as_bool().unwrap(), "{}", case["name"]);
        }
    }
}
