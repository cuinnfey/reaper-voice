-- reaper_voice_talk.lua : push-to-talk from inside REAPER. Give this action a keyboard shortcut in REAPER.
-- First press: start listening. Second press: stop and send. It writes "1" or "0" to <spool>/talk, which the voice loop
-- (started with --ptt spool) watches. No macOS Input Monitoring permission is needed: REAPER handles the key itself.

local R = reaper
local K = {}

function K.spool()
  return rawget(_G, "REAPER_VOICE_SPOOL") or (R.GetResourcePath() .. "/Scripts/reaper_voice_spool")
end

function K.press()
  local path = K.spool() .. "/talk"
  local f = io.open(path, "rb")
  local cur = f and f:read("a") or "0"
  if f then f:close() end
  local new = (cur:match("^1") and "0") or "1"
  local w = io.open(path .. ".tmp", "wb")
  if not w then return nil end
  w:write(new)
  w:close()
  os.rename(path .. ".tmp", path)
  local _, _, section, cmd = R.get_action_context()
  R.SetToggleCommandState(section, cmd, new == "1" and 1 or 0)
  R.RefreshToolbar2(section, cmd)
  return new
end

if rawget(_G, "REAPER_VOICE_TEST") then return K end
K.press()
