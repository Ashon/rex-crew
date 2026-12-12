-- rex-crew integration for Rex.
--
-- It adds:
--   * the "Crew: Open Project…" action (command palette, Option-Cmd-O, or
--     `rex do crew_open`). It lists this machine's projects and those of every
--     host in `rex hosts` that runs rex-crew, and switches to the one picked.
--   * the "Crew: List Projects" action (`rex -S HOST do crew_projects`), which
--     other machines call to list this host's projects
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
--   key      the shortcut for "Crew: Open Project…" (default: "alt+cmd+o");
--            false, "" or "none" binds no key. A key the config already
--            bound to something else is left alone, and the action's
--            description says so.
--   hosts    false (or "false") lists only this machine's projects in the
--            picker (default: every host in `rex hosts` too)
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

local DEFAULT_KEY = "alt+cmd+o"

-- A key as Rex matches it: lowercase, modifier aliases folded, modifiers sorted;
-- each step of a sequence ("ctrl+b>c") the same way.
local MOD_ALIASES = {
  command = "cmd", super = "cmd", meta = "cmd", win = "cmd",
  control = "ctrl", opt = "alt", option = "alt",
}
local MODS = { cmd = true, ctrl = true, alt = true, shift = true }

local function normalize_step(step)
  local mods, key = {}, nil
  for part in step:gmatch("[^+]+") do
    local p = part:lower():gsub("^%s+", ""):gsub("%s+$", "")
    p = MOD_ALIASES[p] or p
    if MODS[p] then mods[#mods + 1] = p else key = p end
  end
  table.sort(mods)
  mods[#mods + 1] = key or ""
  return table.concat(mods, "+")
end

local function normalize_key(key)
  local steps = {}
  for step in tostring(key):gmatch("[^>]+") do steps[#steps + 1] = normalize_step(step) end
  return table.concat(steps, ">")
end

-- The binding this config already has for key (or a sequence starting with
-- it), outside any mode and not ours; nil when the key is free.
local function binding_for(key)
  if type(rex.bindings) ~= "function" then return nil end
  local ok, all = pcall(rex.bindings)
  if not ok or type(all) ~= "table" then return nil end
  local want = normalize_key(key)
  for _, b in ipairs(all) do
    if b.mode == nil and b.action ~= "crew_open" and type(b.key) == "string" then
      local have = normalize_key(b.key)
      if have == want or have:sub(1, #want + 1) == want .. ">" then return b end
    end
  end
  return nil
end

local function crew_runner(cfg)
  return function(argv, timeout)
    local cmd = {}
    if cfg.python then cmd[#cmd + 1] = cfg.python end
    cmd[#cmd + 1] = cfg.cli
    for _, a in ipairs(argv) do cmd[#cmd + 1] = a end
    local r, err = rex.exec(cmd, {
      env = { REX_BIN = cfg.rex_bin, REX_BLOCK = false },
      timeout = timeout or 25,
    })
    if r == nil then error("rex-crew: " .. tostring(err), 0) end
    if not r.ok then
      local msg = r.stderr ~= "" and r.stderr or r.stdout
      error(msg:gsub("%s+$", ""), 0)
    end
    return r.stdout
  end
end

local function pick_project(crew, cfg)
  local argv = { "projects", "--json" }
  if cfg.hosts then argv[#argv + 1] = "--all-hosts" end
  local projects = rex.json.decode(crew(argv))
  local items, rows = {}, {}
  for _, p in ipairs(projects) do
    if p.config then
      local id = tostring(#items + 1)
      rows[id] = p
      local remote = type(p.host) == "string" and p.host ~= ""
      items[#items + 1] = {
        id = id,
        title = p.label or p.name,
        subtitle = p.kind == "home" and (p.root .. " · home crew") or p.root,
        detail = table.concat(p.crew or {}, ", "),
        icon = remote and "server" or "folder",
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
  if picked == nil then return nil end
  local row = rows[picked]
  local host = row.host
  if type(host) ~= "string" or host == "" then host = nil end
  return row.name, host
end

local function define_actions(crew, cfg)
  local description = "Go to a rex-crew project's tab, on this machine or another host, "
    .. "opening or repairing its leader and crew panes"
  if cfg.key_note then description = description .. ". " .. cfg.key_note end
  rex.action{
    name = "crew_open",
    title = "Crew: Open Project…",
    description = description,
    category = "Crew",
    keywords = "rex-crew crew agents leader project tab open restore switch host remote",
    args = { project = "string?", host = "string?" },
    run = function(ctx, args)
      local name, host = args.project, args.host
      if host == "" or host == "local" then host = nil end
      if name == nil or name == "" then
        name, host = pick_project(crew, cfg)
        if name == nil then return end
      end

      local res
      if host then
        -- Rex runs crew_open on that host, from its own config.
        res = rex.json.decode(crew({ "open", "--host", host, name, "--json", "--no-focus",
                                     "--timeout", "45" }, 55))
      else
        local argv = { "open", name, "--json", "--no-focus" }
        if ctx.session_id and not ctx.server then
          argv[#argv + 1] = "--session"
          argv[#argv + 1] = ctx.session_id
        end
        res = rex.json.decode(crew(argv))
        rex.session.focus_window{ session_id = res.session_id, window_id = res.window_id }
      end
      -- The tab may be in another session, or on another host. Ask the app
      -- that ran the action to show it. From the CLI there is no such app, so
      -- don't wait on one.
      if ctx.origin ~= "api" and (host or res.session_id ~= ctx.session_id) then
        pcall(rex.client.queue, "session.select",
          { session_id = res.session_id, window_id = res.window_id })
      end
      return res
    end,
  }

  -- Other machines list this host's projects with `rex -S HOST do crew_projects`.
  rex.action{
    name = "crew_projects",
    title = "Crew: List Projects",
    description = "Return this host's rex-crew projects (used by Crew: Open Project… on other machines)",
    category = "Crew",
    keywords = "rex-crew crew projects list host",
    run = function(ctx, args)
      local host_id
      -- server.status carries host_id (server.whoami doesn't). Callers use it
      -- to spot this machine answering under another host's name.
      local ok, status = pcall(rex.call, "server.status")
      if ok and type(status) == "table" then host_id = status.host_id end
      -- Kept as JSON text: an empty Lua table would come back as {} not [].
      return { host_id = host_id, projects = crew({ "projects", "--json" }) }
    end,
  }
end

M._normalize_key = normalize_key  -- for tests

local function is_off(v)
  return v == false or v == "" or v == "false" or v == "none" or v == "off" or v == "0"
end

-- Leaves a key the user already bound alone: sets cfg.key_note instead.
local function check_key(cfg)
  if cfg.key == nil then return end
  local taken = binding_for(cfg.key)
  if taken then
    cfg.key_note = string.format("%s is already bound to %s%s, so rex-crew left it alone; "
      .. "pass setup{ key = ... } to choose another", cfg.key,
      taken.action or "a function", taken.source and (" (" .. taken.source .. ")") or "")
    cfg.key = nil
  end
end

local function bind_key(cfg)
  if cfg.key == nil then return end
  local ok, err = pcall(rex.bind, cfg.key, "crew_open")
  if not ok then error("rex-crew: can't bind " .. tostring(cfg.key) .. ": " .. tostring(err), 0) end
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
  local key = opts.key
  if key == nil then key = DEFAULT_KEY elseif is_off(key) then key = nil end
  local cfg = {
    cli = opt("cli") or default_cli(),
    python = opt("python"),
    rex_bin = opt("rex_bin"),
    key = key,
    hosts = not is_off(opts.hosts),
  }
  if cfg.cli == nil then
    error("rex-crew: can't tell where this module was loaded from; pass setup{ cli = ... }", 0)
  end
  package.loaded[LOADED] = cfg
  check_key(cfg)
  define_actions(crew_runner(cfg), cfg)
  bind_key(cfg)
  define_resume_rules()
  return true
end

return M
