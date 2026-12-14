//! Where a project's panes are in Rex: project_window() and open_tab().

use serde_json::Value;

use crate::project::Project;
use crate::rex::World;

/// project_window(project, world): the window that holds the project's
/// panes, as (session_id, window_id) as rex gave them: the leader's live
/// pane's, else the one most of the crew's live panes are in (the first of
/// equals in the state's crew order, as Python's max() keeps the first).
pub fn project_window(project: &Project, world: &World) -> Option<(Value, Value)> {
    fn block_of(rec: &Value) -> Option<&str> {
        rec.get("block_id").and_then(Value::as_str)
    }
    let place = |block: Option<&str>| {
        let placed = world.blocks.get(block.filter(|b| world.alive(Some(b)))?)?;
        Some((placed.session_id.clone(), placed.window_id.clone()))
    };
    if let Some(found) = place(project.state.get("leader").and_then(block_of)) {
        return Some(found);
    }
    let mut counts: Vec<((Value, Value), usize)> = Vec::new();
    if let Some(Value::Object(crew)) = project.state.get("crew") {
        for key in crew.values().filter_map(|rec| place(block_of(rec))) {
            match counts.iter_mut().find(|(k, _)| *k == key) {
                Some((_, n)) => *n += 1,
                None => counts.push((key, 1)),
            }
        }
    }
    let most = counts.iter().map(|(_, n)| *n).max()?;
    counts.into_iter().find(|(_, n)| *n == most).map(|(k, _)| k)
}

/// The project's open tab: its window, and every pane in it (sorted), so a
/// focused pane names its tab.
#[derive(Debug, Clone, PartialEq)]
pub struct OpenTab {
    pub session_id: Value,
    pub window_id: Value,
    pub blocks: Vec<String>,
}

/// open_tab(project, world): the project's open tab, or None.
pub fn open_tab(project: &Project, world: &World) -> Option<OpenTab> {
    let (session_id, window_id) = project_window(project, world)?;
    let mut blocks: Vec<String> = world
        .blocks
        .iter()
        .filter(|(_, p)| p.session_id == session_id && p.window_id == window_id)
        .map(|(b, _)| b.clone())
        .collect();
    blocks.sort();
    Some(OpenTab {
        session_id,
        window_id,
        blocks,
    })
}
