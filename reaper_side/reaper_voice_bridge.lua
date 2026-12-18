-- reaper_voice_bridge.lua : the LOADER. Register and run THIS file as the REAPER action. It rarely changes.
--
-- It runs reaper_voice_bridge_core.lua (same folder), checks every 2 s whether that file changed, and swaps in the new
-- code without stopping: copy a new core file over the old one and the next tick uses it. No need to re-run the action
-- or restart REAPER for an upgrade. If the new file does not compile or fails while loading, the old code keeps running
-- and the error goes to <spool>/bridge.log; the same bad file is not tried again until it changes.
--
-- A second launch of this action (set_action_options 1|2) restarts the loader. Whichever instance wrote the newest
-- token in ExtState wins; the older one stops quietly on its next tick, so two loaders never serve the same spool.
--
-- Loader version "1". Uses only: reaper.GetExtState, SetExtState, defer, atexit, set_action_options, time_precise,
-- ShowConsoleMsg.

local R = reaper
local LOADER_VERSION = "1"
local CHECK_EVERY = 2.0

local L = { version = LOADER_VERSION, reloads = 0 }
local core, loaded_src, bad_src, token, core_file

local function core_path()
  local p = rawget(_G, "REAPER_VOICE_CORE_PATH")        -- tests
  if p then return p end
  local src = debug.getinfo(1, "S").source
  local dir = src:match("^@(.*)[/\\][^/\\]*$") or "."
  return dir .. "/reaper_voice_bridge_core.lua"
end

local function slurp(path)
  local f = io.open(path, "rb")
  if not f then return nil end
  local s = f:read("a")
  f:close()
  return s
end

local function say(msg)
  if core and core.log then core.log(msg) end
  R.ShowConsoleMsg("!SHOW:reaper_voice_loader " .. msg .. "\n")
end

-- Compile and run the file's top level (it only builds and returns the module). Returns the module or nil, reason.
local function load_core(src, path)
  local chunk, e = load(src, "@" .. path, "t")
  if not chunk then return nil, "does not compile: " .. tostring(e) end
  rawset(_G, "REAPER_VOICE_MANAGED", true)
  local ok, M = pcall(chunk)
  rawset(_G, "REAPER_VOICE_MANAGED", nil)
  if not ok then return nil, "failed while loading: " .. tostring(M) end
  if type(M) ~= "table" or type(M.init) ~= "function" or type(M.step) ~= "function" then
    return nil, "is not a bridge core (no init and step)"
  end
  return M
end

-- Look at the file; load it when it is new. Returns true when the running code changed.
function L.check()
  local src = slurp(core_file)
  if not src then
    if not core then say("core file missing: " .. core_file) end
    return false
  end
  if src == loaded_src or src == bad_src then return false end
  local M, why = load_core(src, core_file)
  if not M then
    bad_src = src
    say("new core " .. why .. ". Keeping " .. (core and ("version " .. tostring(core.VERSION)) or "nothing running") .. ".")
    return false
  end
  local first = core == nil
  if core then pcall(core.stop, "replaced by a newer file", false) end
  L.reloads = L.reloads + 1
  core, loaded_src, bad_src = M, src, nil
  local ok, e = pcall(core.init, { loader = LOADER_VERSION, reloads = L.reloads })
  if not ok then
    say("core init failed: " .. tostring(e))
  elseif not first then
    core.log("hot reload done: now " .. tostring(core.VERSION))
  end
  return true
end

-- One loop pass. Returns false when this instance has been replaced and must stop.
local last_check = -1e9
function L.tick(force_check)
  if R.GetExtState("reaper_voice", "bridge_token") ~= token then return false end
  local now = R.time_precise()
  if force_check or now - last_check >= CHECK_EVERY then
    last_check = now
    local ok, e = pcall(L.check)
    if not ok then say("reload check failed: " .. tostring(e)) end
  end
  if core then
    local ok, e = xpcall(core.step, debug.traceback)
    if not ok then
      core.log("ERROR in loop: " .. tostring(e))
      R.ShowConsoleMsg("!SHOW:reaper_voice_bridge error (kept running): " .. tostring(e) .. "\n")
    end
  end
  return true
end

local function loop()
  if L.tick() then R.defer(loop) end
end

function L.start()
  core_file = core_path()
  token = tostring(R.time_precise()) .. ":" .. tostring(math.random(1, 1000000000))
  R.SetExtState("reaper_voice", "bridge_token", token, false)
  -- 1|2: launching the action again terminates this instance and starts a new one. 4 / 8: the action shows as on / off.
  if R.set_action_options then R.set_action_options(1 | 2 | 4) end
  R.atexit(function()
    local mine = R.GetExtState("reaper_voice", "bridge_token") == token
    if core then pcall(core.stop, mine and "stopped" or "superseded by a newer instance", mine) end
    if mine and R.set_action_options then R.set_action_options(8) end
  end)
  L.check(true)
  if core then
    R.ShowConsoleMsg("!SHOW:reaper_voice_bridge " .. tostring(core.VERSION) .. " running (loader " .. LOADER_VERSION .. ")\n")
  end
  loop()
end

if rawget(_G, "REAPER_VOICE_TEST") then return L end
L.start()
