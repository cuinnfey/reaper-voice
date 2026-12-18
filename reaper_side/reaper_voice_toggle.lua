-- reaper_voice_toggle.lua : "Voice control on/off". Put this action on a toolbar; the button lights while voice runs.
--
-- Off -> on:  1. opens the voice HUD (reaper_voice_hud.lua) if that action is registered,
--             2. starts the bridge if its heartbeat is not fresh and waits (without blocking REAPER, via defer) up to 30 s
--                for a fresh heartbeat; a second click in that time cancels,
--             3. starts the Python voice loop with reaper_side/voice_launch.sh (no wait), its output in ~/.reaper_voice/logs/voice.log;
--                the loop writes <spool>/voice.pid and <spool>/voice.alive itself.
-- On -> off:  writes <spool>/voice.stop; the loop sees it, cleans up and exits. HUD "stopping" until voice.alive is gone
--             (polled from defer); SIGKILL once, after 5 s, only if it is still there. The bridge keeps running.
-- Which way it goes is decided by <spool>/voice.alive (rewritten every 1 s by the loop; fresh <= 3 s = running), not by the
-- button, so leftovers of a crash or a REAPER restart are handled. NO io.popen / ps / sleep anywhere: at most one
-- reaper.ExecProcess(cmd, -1) per click, and it never waits.
-- If the loop dies or never shows voice.alive, the HUD shows the last voice.log line and the button goes off.
-- Ends after the start or stop finished (it defers only while one is in progress).

local R = reaper
local T = {}

-- The user dir (own data, logs) and the repo path. install.sh writes <user dir>/repo_path (one line: the repo folder).
function T.home()
  return rawget(_G, "REAPER_VOICE_HOME") or os.getenv("REAPER_VOICE_HOME") or ((os.getenv("HOME") or "") .. "/.reaper_voice")
end

function T.repo()
  local f = io.open(T.home() .. "/repo_path", "rb")
  if not f then return nil end
  local s = (f:read("a") or ""):gsub("%s+$", "")
  f:close()
  return s ~= "" and s or nil
end

-- Runs the loop; the loop writes voice.pid and voice.alive.
function T.launch_cmd()
  local repo = T.repo()
  return repo and ("/bin/sh " .. repo .. "/reaper_side/voice_launch.sh") or nil
end

function T.spool()
  local d = rawget(_G, "REAPER_VOICE_SPOOL")
  if d then return d end
  return R.GetResourcePath() .. "/Scripts/reaper_voice_spool"
end

-- The only way this script starts a process: reaper.ExecProcess(cmd, -1) = do not wait, do not read output.
-- Never io.popen: it blocks REAPER's main thread until the command ends (the beachball). Replaced in tests.
function T.spawn(cmd)
  R.ExecProcess(cmd, -1)
end

local function read(path)
  local f = io.open(path, "rb")
  if not f then return nil end
  local s = f:read("a")
  f:close()
  return s
end

function T.pid()
  local s = read(T.spool() .. "/voice.pid")
  return s and tonumber(s:match("%d+"))
end

-- Running = <spool>/voice.alive (a unix time the Python loop rewrites every second) is at most 3 s old. No ps, no fork.
function T.voice_alive()
  local s = read(T.spool() .. "/voice.alive")
  local t = s and tonumber(s:match("%d+"))
  return t ~= nil and os.time() - t <= 3
end

function T.bridge_alive()
  local s = read(T.spool() .. "/heartbeat")
  local t = s and tonumber(s:match("%d+"))
  return t ~= nil and os.time() - t <= 3
end

-- The command id of a registered script, by its file name, from reaper-kb.ini ("SCR 4 0 RS<hash> "Custom: x.lua" x.lua").
function T.script_command(file)
  local kb = read(R.GetResourcePath() .. "/reaper-kb.ini") or ""
  for line in kb:gmatch("[^\r\n]+") do
    local id, path = line:match('^SCR %d+ %d+ (RS%x+) ".-" "?(.-)"?$')
    if id and (path == file or path:sub(-#file - 1) == "/" .. file) then
      local cmd = R.NamedCommandLookup("_" .. id)
      if cmd and cmd ~= 0 then return cmd end
    end
  end
  return nil
end

function T.hud(status, reply)
  local f = io.open(T.spool() .. "/hud.json", "wb")
  if not f then return end
  local clean = (reply or ""):gsub('[%c"\\]', " "):sub(1, 600)       -- keeps the JSON valid whatever a log line holds
  f:write('{"ts":' .. os.time() .. ',"status":"' .. status .. '","heard":"","reply":"' .. clean .. '"}')
  f:close()
end

function T.set_button(on)
  local _, _, section, cmd = R.get_action_context()
  R.SetToggleCommandState(section, cmd, on and 1 or 0)
  R.RefreshToolbar2(section, cmd)
end

T.BRIDGE_WAIT_S = 30          -- how long a bridge we launched may take to show a fresh heartbeat
T.LAUNCH_WAIT_S = 30          -- after launch, voice.alive must show up within this long (Python imports come before models)
T.STOP_WAIT_S = 5             -- after a stop request, SIGKILL if voice.alive is still fresh after this long
T.job = nil

function T.now() return R.time_precise() end

function T.starting_file() return T.spool() .. "/voice.starting" end
function T.stop_file() return T.spool() .. "/voice.stop" end

-- Is a start in progress? The marker holds "<phase> <unix time>"; one older than 40 s is stale and removed.
-- Returns the phase ("bridge" or "launch") or nil.
function T.is_starting()
  local s = read(T.starting_file())
  local t = s and tonumber(s:match("%d+"))
  if t and os.time() - t <= 40 then return s:match("^%a+") or "bridge" end
  if s then os.remove(T.starting_file()) end
  return nil
end

function T.mark(phase)
  local f = io.open(T.starting_file(), "wb")
  if f then f:write(phase .. " " .. os.time()) f:close() end
end

function T.clear_marks()
  os.remove(T.starting_file())
  T.job = nil
end

-- One-line failure for the HUD, and the button goes off.
function T.fail(reason, fix)
  T.clear_marks()
  os.remove(T.spool() .. "/voice.pid")
  T.hud("error", reason .. " " .. fix)
  T.set_button(false)
  return "failed"
end

-- The last non-empty line at the end of logs/voice.log (the exception message of a crash). Plain file read, no tail.
function T.last_log_error()
  local f = io.open(T.home() .. "/logs/voice.log", "rb")
  local tail = ""
  if f then
    local size = f:seek("end")
    f:seek("set", math.max(0, size - 4096))
    tail = f:read("a") or ""
    f:close()
  end
  local last
  for line in tail:gmatch("[^\r\n]+") do
    if line:find("%S") then last = line end
  end
  return last and last:sub(1, 300) or "no message in ~/.reaper_voice/logs/voice.log"
end

function T.launch()
  local cmd = T.launch_cmd()
  if not cmd then
    T.hud("error", "Voice control does not know where the repo is: " .. T.home() .. "/repo_path is missing. Run install.sh again.")
    return
  end
  os.remove(T.spool() .. "/voice.exit")
  os.remove(T.stop_file())
  T.spawn(cmd)                                             -- the one fork of this click
  T.mark("launch")
  T.hud("starting", "Voice control is starting. Loading the speech model takes a few seconds.")
  T.job = { phase = "launched", t0 = T.now() }
  R.defer(T.tick)
end

-- Runs from the defer loop while a start or a stop is in progress. Never blocks: the bridge itself needs REAPER's main thread.
function T.tick()
  local j = T.job
  if not j then return end
  local waited = T.now() - j.t0
  if j.phase == "stopping" then return T.tick_stop(j, waited) end
  if not read(T.starting_file()) then T.job = nil return end   -- cancelled by a second click
  if j.phase == "bridge" then
    if T.bridge_alive() then
      return T.launch()
    elseif waited > T.BRIDGE_WAIT_S then
      return T.fail("The REAPER bridge did not start in " .. T.BRIDGE_WAIT_S .. " s.",
                    "Run the action 'reaper_voice_bridge.lua' once, then click Voice control again.")
    end
  elseif j.phase == "launched" then
    if T.voice_alive() then
      T.clear_marks()                                            -- up: the loop's own HUD text stays
      return
    end
    local hud = read(T.spool() .. "/hud.json") or ""
    if hud:find('"status":"error"', 1, true) then              -- the loop said why itself: keep that text
      T.clear_marks()
      os.remove(T.spool() .. "/voice.pid")
      T.set_button(false)
      return "failed"
    end
    if read(T.spool() .. "/voice.exit") or waited > T.LAUNCH_WAIT_S then
      return T.fail("The voice loop stopped right after it started: " .. T.last_log_error() .. ".",
                    "Details: ~/.reaper_voice/logs/voice.log. Click Voice control again to retry.")
    end
  end
  R.defer(T.tick)
end

function T.start()
  -- leftovers of a crashed run: a stale HUD would say "starting" forever
  os.remove(T.spool() .. "/hud.json")
  local h = T.script_command("reaper_voice_hud.lua")
  if h and R.GetToggleCommandState(h) ~= 1 then R.Main_OnCommand(h, 0) end
  T.set_button(true)
  if T.bridge_alive() then
    T.launch()
    return "started"
  end
  local b = T.script_command("reaper_voice_bridge.lua")
  if not b then
    R.ShowConsoleMsg("reaper_voice: the bridge action is not registered: load reaper_voice_bridge.lua once\n")
    return T.fail("The bridge action is not registered in REAPER.", "Load reaper_voice_bridge.lua once from the Action list.")
  end
  R.Main_OnCommand(b, 0)
  T.mark("bridge")
  T.hud("starting", "Waiting for the REAPER bridge ...")
  T.job = { phase = "bridge", t0 = T.now() }
  R.defer(T.tick)
  return "waiting"
end

-- Stop = write <spool>/voice.stop (no fork). The Python loop sees it within 1 s, cleans up and exits at once.
function T.stop()
  local f = io.open(T.stop_file(), "wb")
  if f then f:write(tostring(os.time())) f:close() end
  T.clear_marks()
  T.hud("stopping", "Voice control is stopping ...")
  T.job = { phase = "stopping", t0 = T.now() }
  R.defer(T.tick)
  return "stopping"
end

function T.finish_stop()
  os.remove(T.stop_file())
  os.remove(T.spool() .. "/voice.pid")
  os.remove(T.spool() .. "/voice.alive")
  os.remove(T.spool() .. "/voice.exit")
  T.job = nil
  T.hud("off", "Voice control is off.")
  T.set_button(false)
  return "stopped"
end

-- The button goes off only when voice.alive is really stale (and the loop took the stop file, or after SIGKILL).
function T.tick_stop(j, waited)
  local taken = not read(T.stop_file())                          -- the loop deletes it when it obeys
  if not T.voice_alive() and (taken or waited >= 1) then return T.finish_stop() end
  if waited >= T.STOP_WAIT_S then
    local pid = T.pid()
    if pid and not j.killed then
      T.spawn("/bin/kill -KILL " .. pid)                         -- one fork, only when the loop ignored the stop file
      j.killed = true
    end
    if not T.voice_alive() or waited >= T.STOP_WAIT_S + 4 then return T.finish_stop() end
  end
  R.defer(T.tick)
end

function T.click()
  local s = read(T.stop_file())
  if s then                                                      -- a stop is already under way (this script was restarted)
    local t = tonumber(s:match("%d+")) or 0
    if os.time() - t > 15 then return T.finish_stop() end        -- stale leftover
    T.job = { phase = "stopping", t0 = T.now() - (os.time() - t) }
    R.defer(T.tick)
    return "stopping"
  end
  if T.voice_alive() then return T.stop() end
  local phase = T.is_starting()
  if phase == "launch" then return T.stop() end                  -- the loop is loading: ask it to stop
  if phase then                                                  -- a second click while waiting for the bridge = cancel
    T.clear_marks()
    T.hud("off", "Voice control is off.")
    T.set_button(false)
    return "cancelled"
  end
  return T.start()
end

if rawget(_G, "REAPER_VOICE_TEST") then return T end
if R.set_action_options then R.set_action_options(1 | 2) end   -- a click while a start is waiting restarts this script (= cancel)
T.click()
