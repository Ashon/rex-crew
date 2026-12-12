-- rex-crew integration for Rex.
--
-- `rex-crew install-rex` copies this file to Rex's config directory as
-- rex_crew.lua, fills in the paths below, and loads it from init.lua.
-- Edits to the installed copy are lost the next time install-rex runs.
--
-- It adds:
--   * the "Crew: Open Project…" action (command palette, or `rex do crew_open`)
--   * resume rules so OpenCode and Codex crew members come back after Rex restarts

local PYTHON = __PYTHON__
local CLI = __REX_CREW_CLI__
local REX_BIN = __REX_BIN__

local function crew(argv)
  local cmd = { PYTHON, CLI }
  for _, a in ipairs(argv) do cmd[#cmd + 1] = a end
  local r, err = rex.exec(cmd, {
    env = { REX_BIN = REX_BIN, REX_BLOCK = false },
    timeout = 25,
  })
  if r == nil then error("rex-crew: " .. tostring(err), 0) end
  if not r.ok then
    local msg = r.stderr ~= "" and r.stderr or r.stdout
    error(msg:gsub("%s+$", ""), 0)
  end
  return r.stdout
end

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
