-- reaper_voice_hud.lua : a small window that shows what voice control heard and answered. Run again to close.
-- Reads <spool>/hud.json and voice_levels.txt (written by the Python voice loop) four times a second. The mic bar at the bottom
-- shows the input device and lets you pick a channel (Channels), mono or a stereo pair, and the Apollo TALK button. Dockable: right-click > Dock.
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

-- ---- Microphone: device, channel list, levels ----------------------------------------------------------
-- The voice loop (Python) owns the audio. It writes <spool>/voice_levels.txt (key=value lines, then "ch<TAB>n<TAB>name<TAB>dB"
-- lines while the list is open) about 4 times a second; this window only reads it and writes <spool>/voice_input.json with
-- the choice (channel, pair, talk, meter). No audio stream here, no blocking call, nothing is drawn from a file read in a loop.
H.mic = { chans = {}, channel = 1, pair = 0, talk = 0, meter = 0, talkch = 0 }
H.expanded, H.scroll, H.hold_until, H.was_down, H.levels_last, H.sent = false, 0, 0, false, nil, false
local ROW_H = 16

function H.parse_levels(s)
  local m = { chans = {} }
  for line in s:gmatch("[^\r\n]+") do
    local n, name, db = line:match("^ch\t(%d+)\t(.-)\t(%-?[%d%.]+)$")
    if n then
      m.chans[#m.chans + 1] = { n = tonumber(n), name = name, db = tonumber(db) }
    else
      local k, v = line:match("^(%w+)=(.*)$")
      if k then m[k] = tonumber(v) or v end
    end
  end
  return m
end

function H.read_levels()
  local f = io.open(H.spool() .. "/voice_levels.txt", "rb")
  if not f then H.mic.live = false; return end
  local s = f:read("a")
  f:close()
  if s == H.levels_last then return end
  H.levels_last = s
  local m = H.parse_levels(s)
  local holding = R.time_precise() < H.hold_until              -- a click just changed these: do not flip them back for a moment
  for _, k in ipairs({ "channel", "pair", "talk", "meter" }) do
    if holding or m[k] == nil then m[k] = H.mic[k] end
  end
  m.live = (tonumber(m.ts) or 0) > os.time() - 4               -- the loop rewrites it every second at least
  H.mic = m
end

function H.write_input()
  local path = H.spool() .. "/voice_input.json"
  local f = io.open(path .. ".tmp", "wb")
  if not f then return end
  f:write(string.format('{"channel":%d,"pair":%d,"talk":%d,"meter":%d}', H.mic.channel or 1, H.mic.pair or 0, H.mic.talk or 0,
    H.expanded and 1 or 0))
  f:close()
  os.remove(path)
  os.rename(path .. ".tmp", path)
  H.sent = true
end

function H.layout(w, h, expanded)
  local bar_h, foot = 46, 16
  local by = h - foot - bar_h
  local L = { bar_y = by, btn_ch = { 10, by + 24, 100, 20 }, btn_pair = { 118, by + 24, 64, 20 }, btn_talk = { 190, by + 24, 118, 20 } }
  if expanded then
    L.list = { 0, 100, w, math.max(0, by - 100) }
    L.text_bottom = 100
  else
    L.text_bottom = by
  end
  return L
end

local function inside(r, x, y) return r and x >= r[1] and x < r[1] + r[3] and y >= r[2] and y < r[2] + r[4] end
H.inside = inside

function H.visible_rows(L) return L.list and math.floor(L.list[4] / ROW_H) or 0 end

function H.clamp_scroll(L)
  local max = math.max(0, #H.mic.chans - H.visible_rows(L))
  H.scroll = math.max(0, math.min(H.scroll, max))
end

-- One click at x,y. Returns what it did: "list" | "channel" | "pair" | "talk" | nil.
function H.click(x, y, L)
  L = L or H.layout(gfx.w, gfx.h, H.expanded)
  if inside(L.btn_ch, x, y) then
    H.expanded = not H.expanded
    H.scroll = 0
    H.hold_until = R.time_precise() + 1.5
    H.write_input()
    return "list"
  elseif inside(L.btn_pair, x, y) then
    H.mic.pair = (H.mic.pair == 1) and 0 or 1
  elseif inside(L.btn_talk, x, y) then
    H.mic.talk = (H.mic.talk == 1) and 0 or 1
  elseif inside(L.list, x, y) then
    local c = H.mic.chans[math.floor((y - L.list[2]) / ROW_H) + H.scroll + 1]
    if not c then return nil end
    H.mic.channel = c.n
    H.mic.talk = 0                                             -- picking a channel by hand ends the TALK-button mode
    H.hold_until = R.time_precise() + 1.5
    H.write_input()
    return "channel"
  else
    return nil
  end
  H.hold_until = R.time_precise() + 1.5
  H.write_input()
  return (inside(L.btn_pair, x, y)) and "pair" or "talk"
end

function H.poll_mouse()
  local down = gfx.mouse_cap & 1 == 1
  local L = H.layout(gfx.w, gfx.h, H.expanded)
  if down and not H.was_down then H.click(gfx.mouse_x, gfx.mouse_y, L) end
  H.was_down = down
  if gfx.mouse_wheel ~= 0 then
    if H.expanded and inside(L.list, gfx.mouse_x, gfx.mouse_y) then
      H.scroll = H.scroll - (gfx.mouse_wheel > 0 and 3 or -3)
    end
    gfx.mouse_wheel = 0
  end
  H.clamp_scroll(L)
end

local function button(r, label, on)
  gfx.set(table.unpack(on and { 0.25, 0.5, 0.85 } or { 0.28, 0.28, 0.28 }))
  gfx.rect(r[1], r[2], r[3], r[4], 1)
  gfx.set(0.95, 0.95, 0.95)
  local tw, th = gfx.measurestr(label)
  gfx.x, gfx.y = r[1] + (r[3] - tw) / 2, r[2] + (r[4] - th) / 2
  gfx.drawstr(label)
end

function H.draw_mic(L)
  local m = H.mic
  gfx.set(0.16, 0.16, 0.16); gfx.rect(0, L.bar_y, gfx.w, gfx.h - L.bar_y, 1)
  gfx.set(0.8, 0.8, 0.8)
  gfx.x, gfx.y = 10, L.bar_y + 4
  if m.live and m.device then
    local ch = m.talk == 1 and m.talkch ~= 0 and ("TALK button, channel " .. m.talkch)
      or ("channel " .. m.channel .. (m.pair == 1 and ("+" .. (m.channel + 1)) or ""))
    gfx.drawstr(string.format("Mic: %s, %s Hz, %s", tostring(m.device), tostring(m.srate), ch))
  else
    gfx.drawstr("Mic: voice control is not running")
  end
  button(L.btn_ch, H.expanded and "Channels  ^" or "Channels  v", H.expanded)
  button(L.btn_pair, m.pair == 1 and "Pair" or "Mono", m.pair == 1)
  button(L.btn_talk, "TALK button", m.talk == 1)
  if m.note and m.note ~= "" then
    gfx.set(1, 0.7, 0.3); gfx.x, gfx.y = 316, L.bar_y + 27
    gfx.drawstr(tostring(m.note):sub(1, 60))
  end
  if L.list then
    gfx.set(0.1, 0.1, 0.1); gfx.rect(L.list[1], L.list[2], L.list[3], L.list[4], 1)
    if #m.chans == 0 then
      gfx.set(0.6, 0.6, 0.6); gfx.x, gfx.y = 10, L.list[2] + 4
      gfx.drawstr(m.live and "Opening all channels ..." or "Start voice control to see the channels.")
    end
    local rows = H.visible_rows(L)
    local barx, barw = math.floor(gfx.w * 0.55), math.floor(gfx.w * 0.30)
    for i = 1, rows do
      local c = m.chans[i + H.scroll]
      if not c then break end
      local y = L.list[2] + (i - 1) * ROW_H
      local picked = c.n == m.channel or (m.pair == 1 and c.n == m.channel + 1)
      if picked then gfx.set(0.2, 0.35, 0.6); gfx.rect(0, y, gfx.w, ROW_H, 1) end
      gfx.set(0.85, 0.85, 0.85); gfx.x, gfx.y = 10, y + 1
      gfx.drawstr(c.n .. "  " .. c.name)
      local frac = math.max(0, math.min(1, (c.db + 80) / 80))
      gfx.set(c.db > -3 and 1 or 0.3, c.db > -3 and 0.3 or 0.8, 0.3)
      gfx.rect(barx, y + 3, math.floor(barw * frac), ROW_H - 6, 1)
      gfx.set(0.6, 0.6, 0.6); gfx.x, gfx.y = barx + barw + 6, y + 1
      gfx.drawstr(c.db <= -100 and "" or string.format("%.0f", c.db))
    end
  end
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
  local L = H.layout(gfx.w, gfx.h, H.expanded)
  gfx.set(0.95, 0.95, 0.95)
  local y = 70
  for _, l in ipairs(wrap(H.data.reply, gfx.w - 20)) do
    if y + 16 > L.text_bottom then break end                   -- the mic bar (and the list when open) own the lower part
    gfx.x, gfx.y = 10, y
    gfx.drawstr(l)
    y = y + 18
  end
  H.draw_mic(L)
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
  H.poll_mouse()
  if R.time_precise() >= next_read then
    next_read = R.time_precise() + 0.25
    H.read()
    H.read_levels()
  end
  H.draw()
  R.defer(H.loop)
end

function H.start()
  local _, _, section, cmd = R.get_action_context()
  if R.set_action_options then R.set_action_options(1 | 4) end    -- run again = close; the action shows as on
  R.atexit(function()
    if R.set_action_options then R.set_action_options(8) end
    H.expanded = false
    if H.sent then H.write_input() end                           -- list closed: the loop stops metering every channel
    gfx.quit()
  end)
  H.load_talk()
  gfx.init("Voice control", 460, 220, 0)
  gfx.setfont(1, "Arial", 15)
  H.release_focus()                                               -- never keep the keyboard; refresh (gfx.update) never takes it
  H.read()
  H.loop()
end

if rawget(_G, "REAPER_VOICE_TEST") then return H end
H.start()
