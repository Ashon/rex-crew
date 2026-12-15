-- rexd's entry point for rex-crew (rex-plugin.toml). rexd loads this file as
-- a module of its own beside init.lua (a copy, or a link with --link), not from
-- the plugin's folder, so it finds rex_crew.lua through rexd.plugin.dir.
-- Options come from `rexd set ashon.rex-crew rex_bin=... cli=...`.
-- rexd = true: this is rexd's own copy of the repository, which has no native
-- build, so rex_crew.lua's default cli is an installed rex-crew.
local plugin = rexd.plugin
local opts = {}
for k, v in pairs(plugin.options or {}) do opts[k] = v end
opts.rexd = true
dofile(plugin.dir .. "/rex/rex_crew.lua").setup(opts)
