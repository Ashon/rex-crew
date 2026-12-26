-- rex-crew integration for Rex.
--
-- It adds:
--   * the "Crew: Open Project…" action (command palette, Option-Cmd-O, or
--     `rex do crew_open`). It lists this machine's projects and those of every
--     host in `rex hosts` that runs rex-crew, each with the
--     members that do something or need the user, and goes to the project or
--     member picked.
--   * "Crew: Next Project" and "Crew: Previous Project" (Shift-Cmd-K and
--     Shift-Cmd-J): go to the next or previous crew project whose tab is open,
--     here or on another host, without opening or repairing anything
--   * "Crew: Update rex-crew" (`rex -S HOST do crew_update`), which
--     `rex-crew update --host` calls to update another host
--   * "Crew: Close Quiet Projects" (`rex -S HOST do crew_close`), which
--     `rex-crew close --idle --all-hosts` calls on other hosts
--   * "Crew: Restart Stale Members" (`rex -S HOST do crew_restart`), which
--     `rex-crew restart --stale --all-hosts` calls on other hosts
--   * the "Crew: List Projects" action (`rex -S HOST do crew_projects`), which
--     other machines call to list this host's projects
--   * resume rules so OpenCode and Codex crew members come back after Rex restarts
--
-- Load it from init.lua and call setup(). `rex-crew install-rex` writes lines
-- that do this, and rexd loads it through rex/config.lua (see rex-plugin.toml):
--
--   package.path = "/path/to/rex-crew/rex/?.lua;" .. package.path
--   require("rex_crew").setup{ rex_bin = "/opt/homebrew/bin/rex" }
--
-- Options, all optional:
--   cli      the rex-crew command (default: libexec/rex-crew-native beside this
--            folder when it is built, else bin/rex-crew there, or
--            Homebrew's opt/rex-crew/bin/rex-crew; in rexd's copy, which has
--            no native build, ~/.local/bin/rex-crew or Homebrew's
--            bin/rex-crew if there is one)
--   rexd     true when rexd loads this (rex/config.lua sets it)
--   python   ignored: the Python that ran it, which init.lua lines written
--            before 0.6.0 still pass; the command runs as it is now
--   rex_bin  the rex command rex-crew uses (default: rex-crew looks for it)
--   key      the shortcut for "Crew: Open Project…", the crew picker
--            (default: "shift+cmd+k"); false, "" or "none" binds no key. A key
--            the config already bound to something else is left alone, and
--            the action's description says so.
--   next_key the shortcut for "Crew: Next Project" (default: none)
--   prev_key the shortcut for "Crew: Previous Project" (default: none); both
--            work like key
--   hosts    false (or "false") lists only this machine's projects in the
--            picker and cycles only through its tabs (default: every host in
--            `rex hosts` too)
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

-- What this file was when Rex loaded it: the Adler-32 checksum and size of
-- its bytes, and the path it was read from, as "aaaabbbb-size@path" with the
-- path's unsafe characters %-escaped (zlib.adler32 in Python gives the same
-- checksum). crew_open carries it in its keywords as rexcrew-lua:..., so
-- `rex-crew update` can tell, from `rex actions`, whether Rex runs the very
-- file now on disk. (Rex keeps no other free-form field of an action.) Lua
-- 5.1 has no bit operations; the checksum needs only %.
local function fingerprint()
  local source = debug.getinfo(1, "S").source or ""
  if source:sub(1, 1) == "@" then source = source:sub(2) end
  local where = "@" .. source:gsub("[^%w/._~-]", function(c)
    return string.format("%%%02X", c:byte())
  end)
  local f = io and io.open and io.open(source, "rb")
  if not f then return "none" .. where end
  local data = f:read("*a") or ""
  f:close()
  local a, b = 1, 0
  for i = 1, #data, 4096 do
    local bytes = { data:byte(i, math.min(i + 4095, #data)) }
    for j = 1, #bytes do
      a = (a + bytes[j]) % 65521
      b = (b + a) % 65521
    end
  end
  return string.format("%04x%04x-%d", b, a, #data) .. where
end

local FINGERPRINT = fingerprint()

-- Shared by every copy of this module within one config load.
local LOADED = "rex_crew.setup"

local function default_cli(from_rexd)
  if DIR == nil then return nil end
  local root = DIR:match("^(.*)/[^/]*$") or "."
  local cli = root .. "/bin/rex-crew"
  -- Homebrew keeps this folder in PREFIX/opt/rex-crew/share/rex-crew and the
  -- command in PREFIX/opt/rex-crew/bin.
  local keg = root:match("^(.*)/share/rex%-crew$")
  local exists = function(path)
    local f = io and io.open and io.open(path, "r")
    if f then f:close() end
    return f ~= nil and f ~= false
  end
  if keg and not exists(cli) and exists(keg .. "/bin/rex-crew") then
    return keg .. "/bin/rex-crew"
  end
  -- A checkout with a build: the build itself, without the stub's sh hop.
  local native = root .. "/libexec/rex-crew-native"
  if not keg and exists(native) then
    return native
  end
  -- rexd's own copy of the repository has no native build (rexd runs no
  -- cargo), so from 0.6.0 its command can't run: use the rex-crew that
  -- install.sh --bin or Homebrew put on PATH, when there is one. Only there:
  -- a checkout without a build fails loudly rather than run another install.
  if from_rexd and io and io.open and not keg and exists(cli)
      and not exists(root .. "/libexec/rex-crew-native") then
    local others = { "/opt/homebrew/bin/rex-crew", "/usr/local/bin/rex-crew" }
    local home = os and os.getenv and os.getenv("HOME")
    if home then table.insert(others, 1, home .. "/.local/bin/rex-crew") end
    for _, other in ipairs(others) do
      if exists(other) then return other end
    end
  end
  return cli
end

-- Each action's key option and default shortcut, in the order they're bound.
-- Next/previous have no default key: the picker (shift+cmd+k) shows every
-- crew with its state, and next_key/prev_key bind them for those who want them.
local KEYS = {
  { option = "key", action = "crew_open", default = "shift+cmd+k" },
  { option = "next_key", action = "crew_next", default = nil },
  { option = "prev_key", action = "crew_prev", default = nil },
}
local OURS = {}
for _, k in ipairs(KEYS) do OURS[k.action] = true end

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
    if b.mode == nil and not OURS[b.action] and type(b.key) == "string" then
      local have = normalize_key(b.key)
      if have == want or have:sub(1, #want + 1) == want .. ">" then return b end
    end
  end
  return nil
end

-- This server's own address and instance. rex-crew runs from an action must
-- reach this server, not whatever REX_SERVER the server inherited when it was
-- started (a throwaway server started from a pane of the real one, say).
local function this_server()
  local ok, st = pcall(rex.call, "server.status")
  if not ok or type(st) ~= "table" then return nil, nil end
  local endpoint
  for _, l in ipairs(st.listeners or {}) do
    if type(l) == "table" and l.transport == "unix" and type(l.endpoint) == "string" then
      if l.primary or endpoint == nil then endpoint = l.endpoint end
    end
  end
  return endpoint, st.instance_id
end

local function crew_runner(cfg)
  -- allow_fail returns stdout even when the command exits non-zero (it still
  -- printed JSON saying why).
  return function(argv, timeout, allow_fail)
    local cmd = { cfg.cli }
    for _, a in ipairs(argv) do cmd[#cmd + 1] = a end
    local endpoint, instance = this_server()
    local r, err = rex.exec(cmd, {
      -- false removes a variable; rex-crew checks the instance before it
      -- acts on a server (check_pinned_server).
      env = { REX_BIN = cfg.rex_bin, REX_BLOCK = false, REX_SESSION = false,
              REX_SERVER = endpoint or false,
              REX_CREW_SERVER_INSTANCE = instance or false },
      timeout = timeout or 25,
    })
    if r == nil then error("rex-crew: " .. tostring(err), 0) end
    if not r.ok and allow_fail and r.stdout ~= "" then return r.stdout end
    if not r.ok then
      local msg = r.stderr ~= "" and r.stderr or r.stdout
      error(msg:gsub("%s+$", ""), 0)
    end
    return r.stdout
  end
end

-- A member's row names at most TASKS_NAMED of its tasks, each title cut to
-- TITLE_WIDTH characters: one can be a whole command.
local TITLE_WIDTH = 40
local TASKS_NAMED = 2

local function cut(text)
  local chars, n = {}, 0
  for c in text:gmatch("[%z\1-\127\194-\244][\128-\191]*") do
    n = n + 1
    if n > TITLE_WIDTH then
      chars[TITLE_WIDTH] = "…"
      break
    end
    chars[n] = c
  end
  return table.concat(chars)
end

local function text_or(v, default)
  if type(v) == "string" and v ~= "" then return v end
  return default
end

-- What a member does, for the second line of its row: its state, then its
-- tasks (background shells and subagents) with how long each has run.
-- Titles are for the screen alone: never log or raise one (it can be a whole
-- command, secrets included).
local function member_says(m, tasks)
  local named = {}
  for i = 1, math.min(#tasks, TASKS_NAMED) do
    local t = type(tasks[i]) == "table" and tasks[i] or {}
    local title = cut(text_or(t.title, "(no title)"))
    named[i] = title .. (text_or(t.elapsed, nil) and (" (" .. t.elapsed .. ")") or "")
  end
  if #tasks > TASKS_NAMED then named[#named + 1] = "+" .. (#tasks - TASKS_NAMED) end
  local says = text_or(m.state, "-")
  return #named > 0 and (says .. " · " .. table.concat(named, ", ")) or says
end

-- The rows below a crew's own: its members that are working, blocked, in an
-- error or have tasks. The list is flat, and an app may drop the leading
-- spaces, so the icon and the crew at the far end tell a member's row without
-- them too.
local LISTED = { working = true, running = true, blocked = true, error = true }

local function member_rows(p, label, add)
  for _, m in ipairs(type(p.members) == "table" and p.members or {}) do
    local name = text_or(m.name, nil)
    local tasks = type(m.tasks) == "table" and m.tasks or {}
    if name and (LISTED[m.state] or #tasks > 0) then
      add({ title = "    " .. name, subtitle = member_says(m, tasks), detail = label,
            icon = "person" }, name)
    end
  end
end

-- One row per crew project, here and on each host, with its state (see
-- `rex-crew overview`): those that need the user first. A host that doesn't
-- answer within the budget shows its last answer, marked stale. Below each
-- crew, its members that do something or need the user. How an app's filter
-- ranks rows isn't documented: a crew's own row has its name as the title and
-- comes before its members', so typing the name and Return is most likely to
-- land there. Returns the project picked, its host, and the member whose row
-- it was (nil for the crew's own row).
local function pick_project(crew, cfg)
  local argv = { "overview", "--json" }
  if cfg.hosts then argv[#argv + 1] = "--all-hosts" end
  local rows = rex.json.decode(crew(argv, 15))
  local items, picks = {}, {}
  for _, p in ipairs(rows) do
    local function add(item, member)
      item.id = tostring(#items + 1)
      items[#items + 1] = item
      picks[item.id] = { row = p, member = member }
    end
    local remote = type(p.host) == "string" and p.host ~= ""
    local where = remote and tostring(p.host_name or p.host) or "this machine"
    local crew_names = type(p.crew) == "table" and table.concat(p.crew, ", ") or ""
    -- The app's pick items have no keywords; the host is in the title and the
    -- members in the subtitle, so the filter finds them whichever fields it reads.
    local label = p.error and where
      or (remote and (tostring(p.name) .. " · " .. where) or tostring(p.name))
    add{
      title = label,
      subtitle = tostring(p.text or "") .. (crew_names ~= "" and (" — " .. crew_names) or ""),
      detail = where,
      icon = remote and "server" or "folder",
    }
    member_rows(p, label, add)
  end
  if #items == 0 then
    error("rex-crew: no projects yet; run `rex-crew init` in a project root", 0)
  end
  local picked = rex.ui.pick{
    title = "Open crew project",
    placeholder = "Filter by project, host or member",
    confirm = "Open",
    items = items,
  }
  if picked == nil then return nil end
  local row = picks[picked].row
  if row.error then
    error("rex-crew: " .. tostring(row.host_name or row.host) .. " isn't answering ("
          .. tostring(row.why or row.error) .. ")", 0)
  end
  local host = row.host
  if type(host) ~= "string" or host == "" then host = nil end
  return row.name, host, picks[picked].member
end

local function describe(cfg, action, text)
  local note = cfg.key_notes[action]
  if note then return text .. ". " .. note end
  return text
end

-- Shows the next or previous open crew project tab. `rex-crew cycle` works out
-- which: the other hosts' tabs come from a cache it keeps fresh in the
-- background, so a keypress doesn't wait on a slow host.
--
-- The app that ran the action can be asked (rex.client.queue) to show only a
-- session of this server: it answers a session.select for another host's
-- session with "Go to Session could not be completed". With --app, rex-crew
-- switches the app to another host's tab itself, through the app's own
-- connection to that host (it needs Remote Control), and otherwise skips that
-- host's tabs and says so; with no tab left to go to, that becomes an error,
-- which the app shows.
local function cycle(crew, cfg, direction)
  return function(ctx, args)
    local argv = { "cycle", direction, "--json", "--no-focus" }
    if ctx.origin ~= "api" then
      argv[#argv + 1] = "--app"
      if ctx.client_id then  -- the app that ran this, when several are connected
        argv[#argv + 1] = "--client"
        argv[#argv + 1] = ctx.client_id
      end
    end
    if ctx.block_id then
      argv[#argv + 1] = "--block"
      argv[#argv + 1] = ctx.block_id
    end
    if ctx.session_id then
      argv[#argv + 1] = "--session"
      argv[#argv + 1] = ctx.session_id
    end
    if not cfg.hosts then argv[#argv + 1] = "--no-hosts" end
    local res = rex.json.decode(crew(argv, 20))
    local t = type(res) == "table" and res.target or nil
    if type(t) ~= "table" then
      if type(res) == "table" and res.stay then return res end  -- the only crew tab
      local notice = type(res) == "table" and res.notice or nil
      error("rex-crew: " .. (notice or "no crew project tab is open"), 0)
    end
    if type(t.host) ~= "string" or t.host == "" then
      pcall(rex.session.focus_window, { session_id = t.session_id, window_id = t.window_id })
      -- From the CLI there is no app to switch, so don't wait on one.
      if ctx.origin ~= "api" then
        local ok, err = pcall(rex.client.queue, "session.select",
          { session_id = t.session_id, window_id = t.window_id })
        if not ok then
          error("rex-crew: couldn't show " .. tostring(t.label) .. ": " .. tostring(err), 0)
        end
      end
    end
    -- Another host's tab: rex-crew switched the app already (res.switched).
    -- Never queue it here, where that session doesn't exist.
    return res
  end
end

local function define_actions(crew, cfg)
  local description = describe(cfg, "crew_open",
    "Go to a rex-crew project's tab, on this machine or another host, "
    .. "opening or repairing its leader and crew panes")
  rex.action{
    name = "crew_open",
    title = "Crew: Open Project…",
    description = description,
    category = "Crew",
    keywords = "rex-crew crew agents leader project tab open restore switch host remote "
      .. "rexcrew-lua:" .. FINGERPRINT,
    args = { project = "string?", host = "string?", member = "string?" },
    run = function(ctx, args)
      local name, host, member = args.project, args.host, text_or(args.member, nil)
      if host == "" or host == "local" then host = nil end
      if name == nil or name == "" then
        name, host, member = pick_project(crew, cfg)
        if name == nil then return end
      end

      local res
      if host then
        -- Rex runs crew_open on that host, from its own config. rex-crew then
        -- switches the app to it through the app's own connection to that host
        -- (Remote Control); this server doesn't have that session.
        local argv = { "open", "--host", host, name, "--json", "--timeout", "35" }
        if member then
          argv[#argv + 1] = "--member"
          argv[#argv + 1] = member
        end
        if ctx.origin == "api" then
          argv[#argv + 1] = "--no-focus"
        elseif ctx.client_id then
          argv[#argv + 1] = "--client"
          argv[#argv + 1] = ctx.client_id
        end
        -- 35 s for the host (its check included), at most 5 s to switch the app:
        -- 40 s and the start-up, well under the 55 s limit.
        res = rex.json.decode(crew(argv, 55))
        if ctx.origin ~= "api" and res.switch_why then
          error("rex-crew: opened " .. tostring(res.project or name) .. " on "
                .. tostring(res.host_name or host) .. ", but can't show it: "
                .. tostring(res.switch_why), 0)
        end
      else
        local argv = { "open", name, "--json" }
        -- A member's row: rex-crew goes on to its pane itself. This action can
        -- focus only within the session it runs in, and the crew's tab may be
        -- in another.
        if member then
          argv[#argv + 1] = "--member"
          argv[#argv + 1] = member
        else
          argv[#argv + 1] = "--no-focus"
        end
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
      if ctx.origin ~= "api" and not host and res.session_id ~= ctx.session_id then
        pcall(rex.client.queue, "session.select",
          { session_id = res.session_id, window_id = res.window_id })
      end
      return res
    end,
  }

  for _, a in ipairs({
    { "crew_next", "next", "Crew: Next Project", "next" },
    { "crew_prev", "prev", "Crew: Previous Project", "previous" },
  }) do
    rex.action{
      name = a[1],
      title = a[3],
      description = describe(cfg, a[1], "Go to the " .. a[4] .. " rex-crew project whose tab "
        .. "is open, on this machine or another host; it opens nothing"),
      category = "Crew",
      keywords = "rex-crew crew project tab cycle switch " .. a[4] .. " host",
      run = cycle(crew, cfg, a[2]),
    }
  end

  -- `rex-crew update --host HOST` runs this on HOST. The update can't reload
  -- Rex's config itself (a reload cancels the action that asked for it), so
  -- it does that from a detached process afterwards; reload_report then says
  -- how that went.
  rex.action{
    name = "crew_update",
    title = "Crew: Update rex-crew",
    description = "Update this host's rex-crew checkout (git pull --ff-only) and apply it "
      .. "(used by `rex-crew update --host` on other machines)",
    category = "Crew",
    keywords = "rex-crew crew update upgrade pull reload host",
    args = { check = "boolean?", restart_idle = "boolean?", all_projects = "boolean?",
             reload_report = "boolean?" },
    run = function(ctx, args)
      args = args or {}
      local argv
      if args.reload_report then
        argv = { "update", "--reload-report" }
      else
        argv = { "update", "--json", "--reload-later" }
        if args.check then argv[#argv + 1] = "--check" end
        if args.restart_idle then argv[#argv + 1] = "--restart-idle" end
        if args.all_projects then argv[#argv + 1] = "--all-projects" end
      end
      -- Kept as JSON text, like crew_projects.
      return { result = crew(argv, 220, true) }
    end,
  }

  -- `rex-crew close --idle --all-hosts` runs this on each other host: it
  -- closes that host's quiet project tabs (no pane runs it, so none is its own).
  rex.action{
    name = "crew_close",
    title = "Crew: Close Quiet Projects",
    description = "Close this host's quiet rex-crew project tabs; `rex-crew open` brings each "
      .. "back with its sessions resumed (used by `rex-crew close --idle --all-hosts`)",
    category = "Crew",
    keywords = "rex-crew crew close park idle quiet tabs host",
    args = { dry_run = "boolean?" },
    run = function(ctx, args)
      local argv = { "close", "--idle", "--json" }
      if args and args.dry_run then argv[#argv + 1] = "--dry-run" end
      -- Kept as JSON text, like crew_update; under the caller's 60 s.
      return { result = crew(argv, 50, true) }
    end,
  }

  -- `rex-crew restart --stale|--all --all-hosts` on other machines.
  rex.action{
    name = "crew_restart",
    title = "Crew: Restart Stale Members",
    description = "Restart this host's crew members that run an older model than their "
      .. "setting (or all of them), each once it is idle, with its session (used by "
      .. "`rex-crew restart --stale --all-hosts`)",
    category = "Crew",
    keywords = "rex-crew crew restart stale model update members host",
    args = { all = "boolean?", leaders = "boolean?", fresh = "boolean?", dry_run = "boolean?" },
    run = function(ctx, args)
      args = args or {}
      local argv = { "restart", args.all and "--all" or "--stale", "--all-projects", "--json" }
      if args.leaders then argv[#argv + 1] = "--leaders" end
      if args.fresh then argv[#argv + 1] = "--fresh" end
      if args.dry_run then argv[#argv + 1] = "--dry-run" end
      -- Kept as JSON text, like crew_close; under the caller's 60 s.
      return { result = crew(argv, 50, true) }
    end,
  }

  -- The picker on other machines asks this host how its crews are doing.
  rex.action{
    name = "crew_overview",
    title = "Crew: Overview",
    description = "Return this host's rex-crew projects and their state (used by "
      .. "Crew: Open Project… on other machines)",
    category = "Crew",
    keywords = "rex-crew crew overview projects state host",
    run = function(ctx, args)
      local host_id
      local ok, status = pcall(rex.call, "server.status")
      if ok and type(status) == "table" then host_id = status.host_id end
      return { host_id = host_id, overview = crew({ "overview", "--json" }, 10) }
    end,
  }

  -- Other machines list this host's projects with `rex -S HOST do crew_projects`.
  rex.action{
    name = "crew_projects",
    title = "Crew: List Projects",
    description = "Return this host's rex-crew projects (used by Crew: Open Project… on other machines)",
    category = "Crew",
    keywords = "rex-crew crew projects list host",
    args = { tabs = "boolean?" },
    run = function(ctx, args)
      local host_id
      -- server.status carries host_id (server.whoami doesn't). Callers use it
      -- to spot this machine answering under another host's name.
      local ok, status = pcall(rex.call, "server.status")
      if ok and type(status) == "table" then host_id = status.host_id end
      -- Kept as JSON text: an empty Lua table would come back as {} not [].
      -- tabs adds each project's open tab, for cycling from other machines.
      local argv = { "projects", "--json" }
      if args and args.tabs then argv[#argv + 1] = "--tabs" end
      return { host_id = host_id, projects = crew(argv) }
    end,
  }
end

M._normalize_key = normalize_key  -- for tests

local function is_off(v)
  return v == false or v == "" or v == "false" or v == "none" or v == "off" or v == "0"
end

-- Leaves a key the user already bound alone, and one an earlier rex-crew
-- action has: drops it from cfg.keys and notes why in cfg.key_notes.
local function check_keys(cfg)
  local mine = {}
  for _, k in ipairs(KEYS) do
    local key = cfg.keys[k.action]
    if key ~= nil then
      local taken = binding_for(key)
      local by
      if taken then
        by = (taken.action or "a function") .. (taken.source and (" (" .. taken.source .. ")") or "")
      elseif mine[normalize_key(key)] then
        by = mine[normalize_key(key)]
      end
      if by then
        cfg.key_notes[k.action] = string.format("%s is already bound to %s, so rex-crew left "
          .. "it alone; pass setup{ %s = ... } to choose another", key, by, k.option)
        cfg.keys[k.action] = nil
      else
        mine[normalize_key(key)] = k.action
      end
    end
  end
end

local function bind_keys(cfg)
  for _, k in ipairs(KEYS) do
    local key = cfg.keys[k.action]
    if key ~= nil then
      local ok, err = pcall(rex.bind, key, k.action)
      if not ok then error("rex-crew: can't bind " .. tostring(key) .. ": " .. tostring(err), 0) end
    end
  end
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
  local keys = {}
  for _, k in ipairs(KEYS) do
    local key = opts[k.option]
    if key == nil then key = k.default elseif is_off(key) then key = nil end
    keys[k.action] = key
  end
  local cfg = {
    cli = opt("cli") or default_cli(opts.rexd == true),
    rex_bin = opt("rex_bin"),
    keys = keys,
    key_notes = {},
    hosts = not is_off(opts.hosts),
  }
  if cfg.cli == nil then
    error("rex-crew: can't tell where this module was loaded from; pass setup{ cli = ... }", 0)
  end
  package.loaded[LOADED] = cfg
  check_keys(cfg)
  define_actions(crew_runner(cfg), cfg)
  bind_keys(cfg)
  define_resume_rules()
  return true
end

return M
