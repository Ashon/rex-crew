-- rex-crew integration for Rex.
--
-- It adds:
--   * the "Crew: Open Project…" action (command palette, or `rex do crew_open`)
--   * resume rules so OpenCode and Codex crew members come back after Rex restarts
--
-- Load it from init.lua and call setup(). `rex-crew install-rex` writes lines
-- that do this, and rexd loads it through rex/config.lua (see rex-plugin.toml):
--
--   package.path = "/path/to/rex-crew/rex/?.lua;" .. package.path
--   require("rex_crew").setup{ python = "/usr/bin/python3" }
--
-- Options, all optional:
--   cli      the rex-crew command (default: bin/rex-crew beside this folder)
--   python   the Python that runs it (default: the command's own #! line)
--   rex_bin  the rex command rex-crew uses (default: rex-crew looks for it)
--
-- setup() works once per config load. Later calls, from a second copy loaded
-- by rexd and by init.lua both for example, change nothing and return false.

local M = {}

-- The folder of this file, from the path Lua loaded it by. Rex gives the path
-- as it is; standard Lua puts "@" in front of it.
local function this_dir()
  local source = debug.getinfo(1, "S").source or ""
  if source:sub(1, 1) == "@" then source = source:sub(2) end
  if source:find("\n", 1, true) or source:sub(1, 1) == "=" then return nil end
  return source:match("^(.*)/[^/]*$")
end

local DIR = this_dir()

-- Shared by every copy of this module within one config load.
local LOADED = "rex_crew.setup"

local function default_cli()
  if DIR == nil then return nil end
  local root = DIR:match("^(.*)/[^/]*$") or "."
  return root .. "/bin/rex-crew"
end

local function crew_runner(cfg)
  return function(argv)
    local cmd = {}
    if cfg.python then cmd[#cmd + 1] = cfg.python end
    cmd[#cmd + 1] = cfg.cli
    for _, a in ipairs(argv) do cmd[#cmd + 1] = a end
    local r, err = rex.exec(cmd, {
      env = { REX_BIN = cfg.rex_bin, REX_BLOCK = false },
      timeout = 25,
    })
    if r == nil then error("rex-crew: " .. tostring(err), 0) end
    if not r.ok then
      local msg = r.stderr ~= "" and r.stderr or r.stdout
      error(msg:gsub("%s+$", ""), 0)
    end
    return r.stdout
  end
end

local function define_action(crew)
  rex.action{
    name = "crew_open",
    title = "Crew: Open Project…",
    description = "Go to a rex-crew project's tab, opening or repairing its leader and crew panes",
    category = "Crew",
    keywords = "rex-crew crew agents leader project tab open restore",
    args = { project = "string?" },
    run = function(ctx, args)
      local name = args.project
      if name == nil or name == "" then
        local projects = rex.json.decode(crew({ "projects", "--json" }))
        local items = {}
        for _, p in ipairs(projects) do
          if p.config then
            items[#items + 1] = {
              id = p.name,
              title = p.name,
              subtitle = p.root,
              detail = table.concat(p.crew or {}, ", "),
              icon = "folder",
            }
          end
        end
        if #items == 0 then
          error("rex-crew: no projects yet; run `rex-crew init` in a project root", 0)
        end
        local picked = rex.ui.pick{
          title = "Open crew project",
          placeholder = "Filter projects",
          confirm = "Open",
          items = items,
        }
        if picked == nil then return end
        name = picked
      end

      local argv = { "open", name, "--json", "--no-focus" }
      if ctx.session_id then
        argv[#argv + 1] = "--session"
        argv[#argv + 1] = ctx.session_id
      end
      local res = rex.json.decode(crew(argv))
      rex.session.focus_window{ session_id = res.session_id, window_id = res.window_id }
      -- The tab may be in another session. Ask the app that ran the action to
      -- show it. From the CLI there is no such app, so don't wait on one.
      if ctx.origin ~= "api" and res.session_id ~= ctx.session_id then
        pcall(rex.client.queue, "session.select",
          { session_id = res.session_id, window_id = res.window_id })
      end
      return res
    end,
  }
end

local function define_resume_rules()
  -- OpenCode crew members run as `opencode --auto --session ses_rc…`. OpenCode
  -- doesn't report how to resume itself yet, so Rex detects the command line.
  rex.set("resume.trust.rexcrew_opencode", {
    command = { "opencode", "--session", rex.match.id },
    flags = {
      ["--auto"] = "keep",
      ["--prompt"] = { "drop", values = 1 },
    },
    detect = true,
  })

  -- Codex crew members, once rex-crew has resumed them by session ID.
  rex.set("resume.trust.rexcrew_codex", {
    command = { "codex", "resume", rex.match.uuid },
    flags = {
      ["--approve-for-me"] = "keep",
      ["-c"] = { "keep", values = 1 },
    },
    detect = true,
  })
end

function M.setup(opts)
  if package.loaded[LOADED] then return false end
  opts = opts or {}
  local function opt(name)
    local v = opts[name]
    if v == "" then return nil end
    return v
  end
  local cfg = {
    cli = opt("cli") or default_cli(),
    python = opt("python"),
    rex_bin = opt("rex_bin"),
  }
  if cfg.cli == nil then
    error("rex-crew: can't tell where this module was loaded from; pass setup{ cli = ... }", 0)
  end
  package.loaded[LOADED] = cfg
  define_action(crew_runner(cfg))
  define_resume_rules()
  return true
end

return M
