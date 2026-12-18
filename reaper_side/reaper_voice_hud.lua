-- reaper_voice_hud.lua : a small window that shows what voice control heard and answered. Run again to close.
-- Reads <spool>/hud.json (written by the Python voice loop) four times a second. Dockable: right-click > Dock.
-- A separate script on purpose: a window problem can never stop the bridge, and the bridge never waits on drawing.

local R = reaper
local H = { last = nil, data = { status = "waiting", heard = "", reply = "No message yet." } }

function H.spool()
  return rawget(_G, "REAPER_VOICE_SPOOL") or (R.GetResourcePath() .. "/Scripts/reaper_voice_spool")
end

-- tiny reader for the flat {"key":"string" or number} object the voice loop writes
function H.parse(s)
  local t = {}
  for k, v in s:gmatch('"([%w_]+)"%s*:%s*"(.-)"%s*[,}]') do t[k] = v:gsub('\\"', '"'):gsub("\\n", " ") end
  for k, v in s:gmatch('"([%w_]+)"%s*:%s*([%d%.]+)') do t[k] = tonumber(v) end
  return t
end

function H.read()
  local f = io.open(H.spool() .. "/hud.json", "rb")
  if not f then return false end
  local s = f:read("a")
  f:close()
  if s == H.last then return false end
  H.last = s
  H.data = H.parse(s)
  return true
end

local function wrap(text, width)
  local lines, line = {}, ""
  for word in tostring(text or ""):gmatch("%S+") do
    if gfx.measurestr(line .. " " .. word) > width and line ~= "" then lines[#lines + 1] = line; line = word
    else line = (line == "" and word) or (line .. " " .. word) end
  end
  if line ~= "" then lines[#lines + 1] = line end
  return lines
end

function H.draw()
  gfx.set(0.12, 0.12, 0.12); gfx.rect(0, 0, gfx.w, gfx.h, 1)
  local st = tostring(H.data.status or "")
  local col = ({ listening = { 1, 0.4, 0.3 }, thinking = { 1, 0.8, 0.3 }, ready = { 0.4, 0.9, 0.5 }, error = { 1, 0.3, 0.3 } })[st]
  gfx.set(table.unpack(col or { 0.7, 0.7, 0.7 }))
  gfx.x, gfx.y = 10, 8
  gfx.drawstr("Voice: " .. st)
  gfx.set(0.75, 0.75, 0.75)
  gfx.x, gfx.y = 10, 30
  gfx.drawstr("Heard: " .. tostring(H.data.heard or ""))
  if H.data.focus and H.data.focus ~= "" then
    gfx.set(0.55, 0.75, 0.95)
    gfx.x, gfx.y = 10, 48
    gfx.drawstr("Focus: " .. tostring(H.data.focus))
  end
  gfx.set(0.95, 0.95, 0.95)
  local y = 70
  for _, l in ipairs(wrap(H.data.reply, gfx.w - 20)) do
    gfx.x, gfx.y = 10, y
    gfx.drawstr(l)
    y = y + 18
  end
  if H.last_key then                                          -- what the window saw: tells a wrong key code from a missing shortcut
    gfx.set(0.6, 0.6, 0.4); gfx.x, gfx.y = 10, gfx.h - 18
    gfx.drawstr((H.talk and H.talk.code and "Talk key: " .. H.talk.code .. " mods " .. H.talk.cap or "No talk shortcut found") .. ". Last " .. H.last_key)
  end
  gfx.update()
end

-- ---- Talk shortcut while this window has the keyboard ------------------------------------------------------
-- A gfx window takes keyboard focus, so REAPER's own shortcut for reaper_voice_talk.lua never fires until the user clicks the
-- arrange view. Fix: read the shortcut from reaper-kb.ini (never hardcoded) and run the talk action from this loop.
-- reaper-kb.ini line: KEY <mods> <code> <_RS command id> <section>. mods: 1 shift, 4 alt/option, 8 cmd (ctrl on Windows),
-- 16 control (win on Windows), 256 = virtual key (F-keys, arrows: not handled here, see shortcut: below).
-- gfx.getchar() returns the plain character (47 for "/") and gfx.mouse_cap holds the modifiers (4 cmd, 8 shift, 16 option,
-- 32 control). Cmd+A..Z come back as 1..26 per the docs. Cmd+"/" is not in the docs: the HUD shows the last Cmd key it saw
-- ("key code N") so a mismatch is visible, and the 'Voice: ' line says when a shortcut was found.
local MOD_TO_CAP = { [1] = 8, [4] = 16, [8] = 4, [16] = 32 }

function H.parse_kb(text, script)
  local id
  for line in text:gmatch("[^\r\n]+") do
    local rs, file = line:match('^SCR%s+%d+%s+%d+%s+(%S+)%s+".-"%s+"?([^"]-)"?%s*$')
    if rs and file:match("[^/\\]*$") == script then id = "_" .. rs; break end
  end
  if not id then return nil end
  for line in text:gmatch("[^\r\n]+") do
    local mods, code, cmd, sec = line:match("^KEY%s+(%d+)%s+(%d+)%s+(%S+)%s+(%d+)")
    if cmd == id and sec == "0" then
      mods, code = tonumber(mods), tonumber(code)
      if mods & 256 == 0 then                                -- shortcut: virtual keys (F13...) are not handled, upgrade when needed
        local cap = 0
        for m, c in pairs(MOD_TO_CAP) do if mods & m ~= 0 then cap = cap | c end end
        return { id = id, cmd = id, code = code, cap = cap, text = line }
      end
      return { id = id, cmd = id, virtual = true, text = line }
    end
  end
  return { id = id, cmd = id }                                -- action exists, no shortcut: the HUD can still run it
end

function H.load_talk()
  local f = io.open(R.GetResourcePath() .. "/reaper-kb.ini", "rb")
  if not f then return end
  local text = f:read("a")
  f:close()
  H.talk = H.parse_kb(text, "reaper_voice_talk.lua")
end

-- Does this key (c, cap from gfx) equal the shortcut?  Letters: uppercase/lowercase and the Cmd+letter 1..26 form.
function H.matches(talk, c, cap)
  if not (talk and talk.code) or c <= 0 then return false end
  local want = cap & (4 | 8 | 16 | 32)
  if want ~= talk.cap then return false end
  if c == talk.code then return true end
  local ch = talk.code
  if ch >= 65 and ch <= 90 then ch = ch + 32 end               -- the ini stores letters as uppercase codes
  if ch >= 97 and ch <= 122 then
    return c == ch or c == ch - 32 or (talk.cap & 4 ~= 0 and c == ch - 96)
  end
  return false
end

local last_fire = -10
function H.poll_keys()
  local fired = false
  for _ = 1, 8 do                                              -- drain the key queue each frame
    local c = gfx.getchar()
    if c <= 0 then
      if c < 0 then return nil end
      break
    end
    local cap = gfx.mouse_cap
    if cap & (4 | 16 | 32) ~= 0 then H.last_key = "key code " .. c .. " mods " .. (cap & 60) end
    if H.matches(H.talk, c, cap) and R.time_precise() - last_fire > 0.4 then   -- 0.4 s: a held key repeats
      last_fire = R.time_precise()
      R.Main_OnCommand(R.NamedCommandLookup(H.talk.cmd), 0)
      fired = true
    end
  end
  return fired
end

-- Give the keyboard back to REAPER's main window. Only with the js_ReaScriptAPI extension; without it do nothing.
function H.release_focus()
  if R.APIExists and R.APIExists("JS_Window_SetFocus") then
    local main = R.GetMainHwnd()
    if main then R.JS_Window_SetFocus(main) end
    return true
  end
  return false
end

local next_read = 0
function H.loop()
  local fired = H.poll_keys()
  if fired == nil then return end                                -- window closed
  if R.time_precise() >= next_read then
    next_read = R.time_precise() + 0.25
    H.read()
  end
  H.draw()
  R.defer(H.loop)
end

function H.start()
  local _, _, section, cmd = R.get_action_context()
  if R.set_action_options then R.set_action_options(1 | 4) end    -- run again = close; the action shows as on
  R.atexit(function()
    if R.set_action_options then R.set_action_options(8) end
    gfx.quit()
  end)
  H.load_talk()
  gfx.init("Voice control", 460, 140, 0)
  gfx.setfont(1, "Arial", 15)
  H.release_focus()                                               -- never keep the keyboard; refresh (gfx.update) never takes it
  H.read()
  H.loop()
end

if rawget(_G, "REAPER_VOICE_TEST") then return H end
H.start()
