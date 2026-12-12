rex-crew is a single-file Python CLI (`bin/rex-crew`) that manages agent crews in Rex,
plus a Rex Lua integration (`rex/rex_crew.lua`), an OpenCode TUI plugin
(`rex/opencode/`), agent skills (`skills/`) and plugin manifests.

- Python 3.8+, standard library only. Keep `bin/rex-crew` a single file.
- Unit tests: `python3 -m unittest discover -s tests -v` (all must pass).
  `shellcheck install.sh` for the installer.
- Code, comments and docs are in English. Keep README.md and the skills in step
  with behavior changes.
- Don't commit, push or delete files unless the task says so.
- End-to-end tests go under `.e2e/` (git-ignored) with an isolated state dir:
  `export REX_CREW_HOME=<a temp dir>` in every shell call. Never touch
  `~/.local/state/rex-crew` or the real crew of this project.
- Before any `rex send`/`send-key` to a block id from a variable, guard it with
  `${B:?}` and make sure it isn't your own `$REX_BLOCK`.
- Clean up what a test starts: Rex tabs, relays, `ses_rc*` OpenCode sessions,
  Codex/Claude test sessions and trust entries.
