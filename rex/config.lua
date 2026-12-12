-- rexd's entry point for rex-crew (rex-plugin.toml). rexd loads this file as
-- a module of its own beside init.lua (a copy, or a link with --link), not from
-- the plugin's folder, so it finds rex_crew.lua through rexd.plugin.dir.
-- Options come from `rexd set ashon.rex-crew python=... rex_bin=... cli=...`.
local plugin = rexd.plugin
dofile(plugin.dir .. "/rex/rex_crew.lua").setup(plugin.options or {})
