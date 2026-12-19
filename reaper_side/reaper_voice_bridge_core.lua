-- reaper_voice_bridge.lua : REAPER side of reaper-voice (phase 4a).
--
-- A persistent ReaScript. A reaper.defer loop polls a spool directory for JSON command
-- files, runs each named op on REAPER's main thread, and writes a JSON reply. It never
-- evaluates strings: unknown ops return unknown_op.
--
-- Spool layout (see README.md in this folder):
--   <spool>/in/<ts>-<id>.json   request, written by Python (tmp + rename)
--   <spool>/out/<id>.json       reply, written here (tmp + rename)
--   <spool>/state.json          {"ts":..,"state":{..}} rewritten after every write op and ~1/s
--   <spool>/heartbeat           integer unix time, rewritten every ~0.5 s
--
-- Spool dir: <REAPER resource path>/Scripts/reaper_voice_spool, or the first line of a
-- file named spool_dir.txt next to this script.
--
-- Every reaper.* call used here is listed in API_CALLS.md with its documented signature.
-- Action ids are never trusted from memory: they are resolved by name at runtime (see
-- ACTIONS) and an op that needs an unresolved action returns "refused".

local M = {}
local VERSION = "0.10.0-batch3c"

local R = reaper

local STALE_REQUEST_S = 15      -- requests older than this (by their "ts") are dropped, not run
local HEARTBEAT_EVERY = 0.5
local STATE_EVERY = 1.0
local MAX_PER_TICK = 8

------------------------------------------------------------------------------------------
-- JSON (small, strict enough for our own protocol)
------------------------------------------------------------------------------------------
local json = {}

local ESC = { ['"'] = '\\"', ["\\"] = "\\\\", ["\b"] = "\\b", ["\f"] = "\\f",
              ["\n"] = "\\n", ["\r"] = "\\r", ["\t"] = "\\t" }

local function enc_str(s)
  return '"' .. s:gsub('[%c"\\]', function(c)
    return ESC[c] or string.format("\\u%04x", c:byte())
  end) .. '"'
end

local function is_array(t)
  local n = 0
  for _ in pairs(t) do n = n + 1 end
  if n == 0 then return true end
  for i = 1, n do if t[i] == nil then return false end end
  return true
end

local function enc(v, out)
  local tv = type(v)
  if tv == "nil" then out[#out + 1] = "null"
  elseif tv == "boolean" then out[#out + 1] = v and "true" or "false"
  elseif tv == "number" then
    if v ~= v or v == math.huge or v == -math.huge then out[#out + 1] = "null"
    elseif math.type(v) == "integer" then out[#out + 1] = string.format("%d", v)
    else out[#out + 1] = string.format("%.14g", v) end
  elseif tv == "string" then out[#out + 1] = enc_str(v)
  elseif tv == "table" then
    if is_array(v) then
      out[#out + 1] = "["
      for i = 1, #v do
        if i > 1 then out[#out + 1] = "," end
        enc(v[i], out)
      end
      out[#out + 1] = "]"
    else
      out[#out + 1] = "{"
      local first = true
      local keys = {}
      for k in pairs(v) do keys[#keys + 1] = tostring(k) end
      table.sort(keys)
      for _, k in ipairs(keys) do
        if not first then out[#out + 1] = "," end
        first = false
        out[#out + 1] = enc_str(k) .. ":"
        local val = v[k]
        if val == nil then val = v[tonumber(k)] end
        enc(val, out)
      end
      out[#out + 1] = "}"
    end
  else
    out[#out + 1] = "null"
  end
end

function json.encode(v)
  local out = {}
  enc(v, out)
  return table.concat(out)
end

local function skip_ws(s, i)
  return s:find("[^ \t\r\n]", i) or #s + 1
end

local dec

local function dec_str(s, i)
  local out, j = {}, i + 1
  while true do
    local c = s:sub(j, j)
    if c == "" then error("unterminated string") end
    if c == '"' then return table.concat(out), j + 1 end
    if c == "\\" then
      local e = s:sub(j + 1, j + 1)
      local map = { b = "\b", f = "\f", n = "\n", r = "\r", t = "\t", ['"'] = '"', ["\\"] = "\\", ["/"] = "/" }
      if map[e] then
        out[#out + 1] = map[e]; j = j + 2
      elseif e == "u" then
        local hex = s:sub(j + 2, j + 5)
        if not hex:match("^%x%x%x%x$") then error("bad \\u escape") end
        local cp = tonumber(hex, 16)
        j = j + 6
        if cp >= 0xD800 and cp <= 0xDBFF and s:sub(j, j + 1) == "\\u" then
          local lo = tonumber(s:sub(j + 2, j + 5), 16)
          if lo and lo >= 0xDC00 and lo <= 0xDFFF then
            cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00)
            j = j + 6
          end
        end
        out[#out + 1] = utf8.char(cp)
      else
        error("bad escape")
      end
    else
      out[#out + 1] = c; j = j + 1
    end
  end
end

dec = function(s, i)
  i = skip_ws(s, i)
  local c = s:sub(i, i)
  if c == "{" then
    local t = {}
    i = skip_ws(s, i + 1)
    if s:sub(i, i) == "}" then return t, i + 1 end
    while true do
      i = skip_ws(s, i)
      if s:sub(i, i) ~= '"' then error("expected key at " .. i) end
      local k
      k, i = dec_str(s, i)
      i = skip_ws(s, i)
      if s:sub(i, i) ~= ":" then error("expected ':' at " .. i) end
      local v
      v, i = dec(s, i + 1)
      t[k] = v
      i = skip_ws(s, i)
      local d = s:sub(i, i)
      if d == "}" then return t, i + 1 end
      if d ~= "," then error("expected ',' or '}' at " .. i) end
      i = i + 1
    end
  elseif c == "[" then
    local t, n = {}, 0
    i = skip_ws(s, i + 1)
    if s:sub(i, i) == "]" then return t, i + 1 end
    while true do
      local v
      v, i = dec(s, i)
      n = n + 1
      t[n] = v            -- a JSON null leaves a hole; protocol arrays never contain null
      i = skip_ws(s, i)
      local d = s:sub(i, i)
      if d == "]" then return t, i + 1 end
      if d ~= "," then error("expected ',' or ']' at " .. i) end
      i = i + 1
    end
  elseif c == '"' then
    return dec_str(s, i)
  elseif s:sub(i, i + 3) == "true" then return true, i + 4
  elseif s:sub(i, i + 4) == "false" then return false, i + 5
  elseif s:sub(i, i + 3) == "null" then return nil, i + 4
  else
    local num = s:match("^-?%d+%.?%d*[eE]?[+-]?%d*", i)
    if not num or num == "" then error("unexpected character at " .. i) end
    return tonumber(num), i + #num
  end
end

function json.decode(s)
  local v, i = dec(s, 1)
  i = skip_ws(s, i)
  if i <= #s then error("trailing characters at " .. i) end
  return v
end

M.json = json

------------------------------------------------------------------------------------------
-- small helpers
------------------------------------------------------------------------------------------
local function err(code, message) return nil, code, message end

local function read_file(path)
  local f = io.open(path, "rb")
  if not f then return nil end
  local s = f:read("a")
  f:close()
  return s
end

local function write_atomic(path, text)
  local tmp = path .. ".tmp"
  local f = io.open(tmp, "wb")
  if not f then return false end
  f:write(text)
  f:close()
  if os.rename(tmp, path) then return true end   -- replaces atomically on macOS/Linux
  os.remove(path)                                -- Windows: rename fails if the target exists
  return os.rename(tmp, path) and true or false
end

local function db_to_amp(db)
  if db <= -150 then return 0.0 end
  return 10 ^ (db / 20)
end

local function amp_to_db(a)
  if a <= 0.0000000298 then return -150.0 end   -- 10^(-150/20) ~ 3.16e-8
  return 20 * math.log(a, 10)
end

local function round(x, n)
  local m = 10 ^ (n or 0)
  return math.floor(x * m + 0.5) / m
end

local function norm_key(s)
  return (tostring(s):lower():gsub("[^%w]", ""))
end

local FX_PREFIX = { VST = true, VSTI = true, VST3 = true, VST3I = true, AU = true, AUI = true, JS = true,
                    CLAP = true, CLAPI = true, DX = true, DXI = true, LV2 = true, LV2I = true }

-- "VST: ReaEQ (Cockos)" -> "ReaEQ", "JS: Volume Adjustment" -> "Volume Adjustment"
local function clean_fx_name(raw)
  local s = raw or ""
  local prefix, rest = s:match("^(%w+):%s*(.*)$")
  if prefix and FX_PREFIX[prefix:upper()] then s = rest end
  s = s:gsub("%s*%b()%s*$", "")
  return s
end

local function sanitize_filename(name)
  return (name:gsub('[/\\:%*%?"<>|%c]', "_"))
end

local function has_rpp_ext(path)
  return type(path) == "string" and path:lower():match("%.rpp$") ~= nil
end

local function dirname(path)
  return path:match("^(.*)[/\\][^/\\]*$")
end

local function is_abs(path)
  return type(path) == "string" and (path:sub(1, 1) == "/" or path:match("^%a:[/\\]") ~= nil
                                     or path:sub(1, 2) == "\\\\")
end

-- first number in a display string; "1.5k" -> 1500; "-inf" and "Off" -> nil
local function parse_display(s)
  if type(s) ~= "string" then return nil end
  local low = s:lower()
  if low:find("inf") then return nil end
  local num, suffix = s:match("([-+]?%d*%.?%d+)%s*([kK]?)")
  if not num then return nil end
  local v = tonumber(num)
  if not v then return nil end
  if suffix ~= "" then v = v * 1000 end
  return v
end

local function parse_position(p)
  if p == nil or p == "" then return nil end
  if type(p) == "number" then return p end
  local s = tostring(p):gsub("^%s+", ""):gsub("%s+$", "")
  if s:match("^%d+%.?%d*$") then return tonumber(s) end
  local m, sec = s:match("^(%d+):(%d+%.?%d*)$")
  if m then return tonumber(m) * 60 + tonumber(sec) end
  local h, m2, s2 = s:match("^(%d+):(%d+):(%d+%.?%d*)$")
  if h then return tonumber(h) * 3600 + tonumber(m2) * 60 + tonumber(s2) end
  return nil
end

------------------------------------------------------------------------------------------
-- paths and spool
------------------------------------------------------------------------------------------
local function script_dir()
  local src = debug.getinfo(1, "S").source
  return src:match("^@(.*)[/\\][^/\\]*$")
end

local function spool_dir()
  local d = script_dir()
  if d then
    local s = read_file(d .. "/spool_dir.txt")
    if s then
      local line = s:match("^[^\r\n]+")
      if line and line ~= "" then return line end
    end
  end
  return R.GetResourcePath() .. "/Scripts/reaper_voice_spool"
end

local S = { dir = nil, inbox = nil, outbox = nil }

local function init_spool(dir)
  S.dir = dir or spool_dir()
  S.inbox, S.outbox = S.dir .. "/in", S.dir .. "/out"
  R.RecursiveCreateDirectory(S.inbox, 0)
  R.RecursiveCreateDirectory(S.outbox, 0)
end

-- <spool>/bridge.log: one line per op start, per op failure and per caught error, plus the exit.
-- A line is written (and the file closed) before an op runs, so if REAPER ever kills the script
-- mid-op the last "begin" line names the op. Rotated to bridge.log.1 at ~200 KB.
local LOG_MAX = 200000
local last_op = "(none yet)"

local function log(msg)
  if not S.dir then return end
  pcall(function()
    local path = S.dir .. "/bridge.log"
    local f = io.open(path, "ab")
    if not f then return end
    if f:seek("end") > LOG_MAX then
      f:close(); os.remove(path .. ".1"); os.rename(path, path .. ".1")
      f = io.open(path, "ab")
      if not f then return end
    end
    f:write(os.date("%Y-%m-%d %H:%M:%S"), " ", tostring(msg), "\n")
    f:close()
  end)
end

local function write_heartbeat()
  write_atomic(S.dir .. "/heartbeat", tostring(os.time()))
end

local function with_traceback(e)
  return (debug and debug.traceback) and debug.traceback(tostring(e), 2) or tostring(e)
end

------------------------------------------------------------------------------------------
-- actions resolved by name at runtime (never hardcoded blind)
------------------------------------------------------------------------------------------
-- names: exact action names (case-insensitive) to look for in the Main section.
-- fallback: ids tried only if their own name, read back with kbd_getTextFromCmd, contains `must`.
local ACTIONS = {
  stop_delete = { names = { "transport: stop (delete all recorded media)" }, fallback = { 40668 },
                  must = "delete all recorded media" },
  -- stops while recording must save the takes without REAPER's modal "save or delete" prompt,
  -- which freezes the defer loop. 40667 is the documented id; the name is checked first.
  stop_save   = { names = { "transport: stop (save all recorded media)" }, fallback = { 40667 },
                  must = "save all recorded media" },
  metronome   = { names = { "options: toggle metronome", "options: enable metronome" },
                  fallback = { 40364, 41745 }, must = "metronome" },
  new_tab     = { names = { "file: new project tab" }, fallback = { 40859 }, must = "new project tab" },
  -- batch 2: only the "auto-close" render variant. The dialog variant is modal and would freeze this script.
  render_last = { names = { "file: render project, using the most recent render settings, auto-close render dialog" },
                  fallback = { 42230 }, must = "auto-close" },
  trim_env_toggle = { names = { "track: toggle track trim envelope visible" },      -- id 42020 on REAPER 7.58 (listed live)
                      fallback = { 42020 }, must = "trim envelope" },
  rec_normal = { names = { "record: set record mode to normal" }, fallback = { 40252 }, must = "normal" },
  rec_punch_time = { names = { "record: set record mode to time selection auto-punch" }, fallback = { 40076 }, must = "auto-punch" },
  rec_punch_items = { names = { "record: set record mode to selected item auto-punch" }, fallback = { 40253 }, must = "auto-punch" },
  preroll = { names = { "pre-roll: toggle pre-roll on record" }, fallback = { 41819 }, must = "pre-roll" },
  countin_on = { names = { "sws/aw: enable count-in before recording" }, fallback = {}, must = "count-in" },
  countin_off = { names = { "sws/aw: disable count-in before recording" }, fallback = {}, must = "count-in" },
  takes_lanes = { names = { "options: new recording adds lanes (new lanes play exclusively)" }, fallback = {}, must = "lanes" },
  takes_layers = { names = { "options: new recording adds media items in layers" }, fallback = {}, must = "layers" },
  takes_overwrite = { names = { "options: new recording does not add lanes" }, fallback = {}, must = "lanes" },
  take_next = { names = { "take: switch items to next take" }, fallback = { 40125 }, must = "next take" },
  take_prev = { names = { "take: switch items to previous take" }, fallback = { 40126 }, must = "previous take" },
  take_delete = { names = { "take: delete active take from items" }, fallback = { 40129 }, must = "delete active take" },
  take_crop = { names = { "take: crop to active take in items" }, fallback = { 40131 }, must = "crop to active" },
  freeze_stereo = { names = { "track: freeze to stereo (render pre-fader, save/remove items and online fx)", "track: freeze to stereo" }, fallback = { 41223 }, must = "freeze to stereo" },
  freeze_mono = { names = { "track: freeze to mono (render pre-fader, save/remove items and online fx)", "track: freeze to mono" }, fallback = { 40901 }, must = "freeze to mono" },
  unfreeze = { names = { "track: unfreeze tracks (restore previously saved items and fx)" }, fallback = { 41644 }, must = "unfreeze" },
  apply_fx = { names = { "item: apply track/take fx to items" }, fallback = { 40209 }, must = "apply track/take fx" },
  mixer_toggle = { names = { "view: toggle mixer visible" }, fallback = { 40078 }, must = "mixer" },
  vol_env_toggle = { names = { "track: toggle track volume envelope visible" }, fallback = { 40406 }, must = "volume envelope" },
}

local action_index = nil
local action_cache = {}

local function load_action_index()
  action_index = {}
  local sec = R.SectionFromUniqueID(0)       -- 0 = Main section
  local i = 0
  while i < 100000 do
    local id, name = R.kbd_enumerateActions(sec, i)
    if not id or id == 0 then break end
    if name and name ~= "" then action_index[name:lower()] = id end
    i = i + 1
  end
end

local function find_action(key)
  if action_cache[key] ~= nil then return action_cache[key] or nil end
  local spec = ACTIONS[key]
  if not action_index then load_action_index() end
  for _, n in ipairs(spec.names) do
    local id = action_index[n]
    if id then action_cache[key] = id; return id end
  end
  local sec = R.SectionFromUniqueID(0)
  for _, id in ipairs(spec.fallback) do
    local txt = R.kbd_getTextFromCmd(id, sec)
    if txt and txt:lower():find(spec.must, 1, true) then action_cache[key] = id; return id end
  end
  action_cache[key] = false
  return nil
end

local function need_action(key)
  local id = find_action(key)
  if not id then
    return nil, "refused", "REAPER action '" .. ACTIONS[key].names[1] ..
      "' was not found in the Main action list. Bridge cannot do this op."
  end
  return id
end

------------------------------------------------------------------------------------------
-- track / project lookup
------------------------------------------------------------------------------------------
local function all_projects()
  local list, i = {}, 0
  while true do
    local p, fn = R.EnumProjects(i)
    if not p then break end
    list[#list + 1] = { proj = p, path = fn or "", idx = i }
    i = i + 1
  end
  return list
end

-- Reaper has no project GUID. Saved projects use their path, unsaved ones the tab pointer.
local function project_guid(p)
  if p.path ~= "" then return "proj:" .. p.path end
  return "tab:" .. tostring(p.proj)
end

local function project_name(p)
  if p.path ~= "" then return ((p.path:match("([^/\\]+)$") or p.path):gsub("%.[Rr][Pp][Pp]$", "")) end
  local n = R.GetProjectName(p.proj, "")
  if n and n ~= "" then return (n:gsub("%.[Rr][Pp][Pp]$", "")) end
  return "Untitled"
end

local function active_project()
  local p, fn = R.EnumProjects(-1)
  return { proj = p, path = fn or "", idx = -1 }
end

-- A project counts as saved only with an absolute path whose folder exists. A relative path
-- (left behind by a failed save, e.g. "_2026-12-17.RPP") means unsaved.
local function project_saved(p)
  if p.path == "" or not is_abs(p.path) then return false end
  local d = dirname(p.path)
  return d ~= nil and d ~= "" and (R.file_exists(p.path) or R.file_exists(d))
end

local function track_map(proj)
  local m = {}
  for i = 0, R.CountTracks(proj) - 1 do
    local tr = R.GetTrack(proj, i)
    m[R.GetTrackGUID(tr)] = tr
  end
  return m
end

local function resolve_tracks(guids, proj)
  local m = track_map(proj or 0)
  local out = {}
  for _, g in ipairs(guids) do
    if not m[g] then return nil, "not_found", "track not found: " .. tostring(g) end
    out[#out + 1] = m[g]
  end
  return out
end

------------------------------------------------------------------------------------------
-- FX helpers
------------------------------------------------------------------------------------------
local function fx_names(tr)
  local out = {}
  for i = 0, R.TrackFX_GetCount(tr) - 1 do
    local _, raw = R.TrackFX_GetFXName(tr, i, "")
    out[#out + 1] = clean_fx_name(raw)
  end
  return out
end

local function find_fx(tr, name)
  local want = norm_key(name)
  for i = 0, R.TrackFX_GetCount(tr) - 1 do
    local _, raw = R.TrackFX_GetFXName(tr, i, "")
    if norm_key(clean_fx_name(raw)) == want then return i end
  end
  return nil
end

local function param_name(tr, fx, p)
  local _, n = R.TrackFX_GetParamName(tr, fx, p, "")
  return n or ""
end

local reaeq_find_param, reaeq_params_view      -- defined with the ReaEQ helpers below
local function find_param(tr, fx, name)
  local rp = reaeq_find_param(tr, fx, name)
  if rp then return rp end
  for p = 0, R.TrackFX_GetNumParams(tr, fx) - 1 do
    if param_name(tr, fx, p) == name then return p end
  end
  return nil
end

-- display string of a normalized value. FormatParamValueNormalized only works for plugins with
-- Cockos VST extensions; otherwise set, read, and restore.
local function display_at(tr, fx, p, norm)
  local ok, s = R.TrackFX_FormatParamValueNormalized(tr, fx, p, norm, "")
  if ok and s and s ~= "" then return s end
  local cur = R.TrackFX_GetParamNormalized(tr, fx, p)
  R.TrackFX_SetParamNormalized(tr, fx, p, norm)
  local _, s2 = R.TrackFX_GetFormattedParamValue(tr, fx, p, "")
  R.TrackFX_SetParamNormalized(tr, fx, p, cur)
  return s2 or ""
end

-- {numeric=true, lo, hi, increasing} when the display is a number that varies over 0..1.
local function display_range(tr, fx, p)
  local lo = parse_display(display_at(tr, fx, p, 0.0))
  local hi = parse_display(display_at(tr, fx, p, 1.0))
  if lo and hi and lo ~= hi then
    return { numeric = true, lo = math.min(lo, hi), hi = math.max(lo, hi), increasing = hi > lo }
  end
  return { numeric = false, lo = 0.0, hi = 1.0, increasing = true }
end

-- normalized value whose display is closest to `target` (binary search, display is monotonic)
local function norm_for_display(tr, fx, p, target, rng)
  local a, b = 0.0, 1.0
  for _ = 1, 40 do
    local mid = (a + b) / 2
    local d = parse_display(display_at(tr, fx, p, mid))
    if not d then return nil end
    if (d < target) == rng.increasing then a = mid else b = mid end
  end
  return (a + b) / 2
end

local function describe_param(tr, fx, p)
  local rng = display_range(tr, fx, p)
  local norm = R.TrackFX_GetParamNormalized(tr, fx, p)
  local _, disp = R.TrackFX_GetFormattedParamValue(tr, fx, p, "")
  local value = norm
  local name = param_name(tr, fx, p)
  if rng.numeric then
    value = parse_display(disp) or parse_display(display_at(tr, fx, p, norm)) or norm
  elseif name:lower():find("type", 1, true) and disp and disp ~= "" then
    -- shortcut: enum params named "Type..." report their display as a lowercase word ("highpass"),
    -- which is what the Python alias table compares against. Other non-numeric params report norm.
    value = norm_key(disp)
  end
  return { name = name, value = value, min = rng.lo, max = rng.hi,
           norm = norm, display = disp or "", numeric = rng.numeric }
end

-- set a param from a value in the same units describe_param reports
local function set_param_value(tr, fx, p, value)
  local rng = display_range(tr, fx, p)
  local norm
  if rng.numeric then
    local v = math.max(rng.lo, math.min(rng.hi, value))
    norm = norm_for_display(tr, fx, p, v, rng)
    if not norm then return nil, "refused", "could not convert display value for parameter" end
  else
    norm = math.max(0.0, math.min(1.0, value))
  end
  R.TrackFX_SetParamNormalized(tr, fx, p, norm)
  local _, disp = R.TrackFX_GetFormattedParamValue(tr, fx, p, "")
  return { norm = norm, display = disp or "" }
end

------------------------------------------------------------------------------------------
-- recording tracking (which items did the last recording create)
------------------------------------------------------------------------------------------
local rec = { active = false, start_time = nil, start_pos = 0.0, armed = {}, last_take = nil }

local function item_guid(item)
  local _, g = R.GetSetMediaItemInfo_String(item, "GUID", "", false)
  return g
end

local function update_recording()
  local ps = R.GetPlayState()
  local recording = (ps & 4) ~= 0
  if recording and not rec.active then
    rec.active = true
    rec.start_time = R.time_precise()
    rec.start_pos = R.GetPlayPosition()
    rec.armed = {}
    for i = 0, R.CountTracks(0) - 1 do
      local tr = R.GetTrack(0, i)
      if R.GetMediaTrackInfo_Value(tr, "I_RECARM") > 0 then rec.armed[#rec.armed + 1] = R.GetTrackGUID(tr) end
    end
  elseif not recording and rec.active then
    rec.active = false
    local m = track_map(0)
    local tracks, items = {}, {}
    for _, g in ipairs(rec.armed) do
      local tr = m[g]
      if tr then
        local found = false
        for j = 0, R.CountTrackMediaItems(tr) - 1 do
          local it = R.GetTrackMediaItem(tr, j)
          -- shortcut: items starting within 1 s of the record start are taken as "the take".
          if R.GetMediaItemInfo_Value(it, "D_POSITION") >= rec.start_pos - 1.0 then
            items[#items + 1] = item_guid(it); found = true
          end
        end
        if found then tracks[#tracks + 1] = g end
      end
    end
    rec.last_take = (#items > 0) and { tracks = tracks, items = items } or nil
  end
end

------------------------------------------------------------------------------------------
-- state snapshot (same shape as MockReaperClient.get_state)
------------------------------------------------------------------------------------------
local last_touched_override = nil   -- {guid, fx_index, param, real_key}

local function transport_name()
  local ps = R.GetPlayState()
  if (ps & 4) ~= 0 then return (ps & 2) ~= 0 and "paused" or "recording" end
  if (ps & 2) ~= 0 then return "paused" end
  if (ps & 1) ~= 0 then return "playing" end
  return "stopped"
end

local function track_color(tr)
  local c = R.GetMediaTrackInfo_Value(tr, "I_CUSTOMCOLOR")
  c = math.floor(c)
  if (c & 0x1000000) == 0 then return 0 end
  local r, g, b = R.ColorFromNative(c & 0xFFFFFF)
  return (r << 16) | (g << 8) | b
end

local function track_entry(tr, index)
  local _, name = R.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
  return {
    guid = R.GetTrackGUID(tr), index = index, name = name or "",
    depth = math.floor(R.GetMediaTrackInfo_Value(tr, "I_FOLDERDEPTH")),
    color = track_color(tr),
    armed = R.GetMediaTrackInfo_Value(tr, "I_RECARM") > 0,
    muted = R.GetMediaTrackInfo_Value(tr, "B_MUTE") > 0,
    soloed = R.GetMediaTrackInfo_Value(tr, "I_SOLO") > 0,
    vol_db = round(amp_to_db(R.GetMediaTrackInfo_Value(tr, "D_VOL")), 3),
    pan = round(R.GetMediaTrackInfo_Value(tr, "D_PAN"), 4),
    selected = R.GetMediaTrackInfo_Value(tr, "I_SELECTED") > 0,
    fx = fx_names(tr),
  }
end

local function real_touched()
  local ok, tn, fxn, pn = R.GetLastTouchedFX()
  if ok and (tn >> 16) == 0 and tn > 0 and (fxn >> 24) == 0 then
    local tr = R.GetTrack(0, tn - 1)
    if tr then
      local real = { guid = R.GetTrackGUID(tr), fx_index = fxn & 0xFFFFFF, param = param_name(tr, fxn & 0xFFFFFF, pn) }
      return real, real.guid .. ":" .. real.fx_index .. ":" .. real.param
    end
  end
  return nil, ""
end

-- add_fx / add_eq_band count as "touched" until the user touches something else.
local function set_touched(value)
  local ok, _, key = pcall(real_touched)
  if not ok then key = "" end                    -- bookkeeping only: never fail an op over it
  last_touched_override = { value = value, real_key = key }
end

local function last_touched()
  local real, key = real_touched()
  if last_touched_override then
    if last_touched_override.real_key == key then return last_touched_override.value end
    last_touched_override = nil
  end
  return real
end

local function markers_list(proj)
  local out, i = {}, 0
  while true do
    local ret, isrgn, pos, _, name = R.EnumProjectMarkers3(proj, i)
    if not ret or ret == 0 then break end
    if not isrgn then out[#out + 1] = { name = name or "", pos = pos } end
    i = i + 1
  end
  return out
end

local function metronome_on()
  local id = find_action("metronome")
  if not id then return false end
  return R.GetToggleCommandState(id) == 1
end

local function build_state()
  update_recording()
  local act = active_project()
  local tracks = {}
  for i = 0, R.CountTracks(0) - 1 do tracks[#tracks + 1] = track_entry(R.GetTrack(0, i), i + 1) end
  local others = {}
  for _, p in ipairs(all_projects()) do
    if p.proj ~= act.proj then
      local ts = {}
      for i = 0, R.CountTracks(p.proj) - 1 do
        local tr = R.GetTrack(p.proj, i)
        local _, name = R.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
        ts[#ts + 1] = { guid = R.GetTrackGUID(tr), name = name or "", index = i + 1,
                        depth = math.floor(R.GetMediaTrackInfo_Value(tr, "I_FOLDERDEPTH")), fx = fx_names(tr) }
      end
      others[#others + 1] = { guid = project_guid(p), name = project_name(p), path = p.path, tracks = ts }
    end
  end
  local elapsed = rec.active and (R.time_precise() - rec.start_time) or 0.0
  local unresolved = {}
  for key in pairs(ACTIONS) do if not find_action(key) then unresolved[#unresolved + 1] = key end end
  table.sort(unresolved)
  return {
    project = { guid = project_guid(act), path = act.path, name = project_name(act), saved = project_saved(act),
               dirty = (R.IsProjectDirty and R.IsProjectDirty(act.proj) or 0) ~= 0 },
    tracks = tracks,
    transport = transport_name(),
    metronome = metronome_on(),
    markers = markers_list(0),
    cursor = R.GetCursorPosition(),
    loop = R.GetSetRepeat(-1) == 1,
    recording = { active = rec.active, elapsed = round(elapsed, 2) },
    last_take = rec.last_take and { tracks = rec.last_take.tracks } or nil,
    last_touched = last_touched(),
    open_projects = others,
    bridge = { version = VERSION, reaper = R.GetAppVersion(), unresolved_actions = unresolved, loader = M.host },
  }
end

------------------------------------------------------------------------------------------
-- ops
------------------------------------------------------------------------------------------
local ops = {}        -- name -> function(args) -> result | nil, code, message
local READ_OPS = { get_state = true, file_exists = true, default_project_dir = true, list_installed_fx = true,
                   get_fx_params = true, list_open_projects = true, describe_track = true, get_tempo = true,
                   list_markers = true, track_channels = true, input_info = true,
                   track_volume_mode = true, preset_info = true, preset_scan = true, fx_snapshot = true, render_get = true,
                   list_actions = true, list_items = true, mic_baseline_get = true, undo_info = true,
                   read_notes = true, fx_io_info = true, trim_info = true, track_peak = true, audio_device = true }

local function template_path(name)
  return R.GetResourcePath() .. "/ProjectTemplates/" .. sanitize_filename(name) .. ".RPP"
end

-- reads ----------------------------------------------------------------------------------
function ops.get_state() return { state = build_state() } end

function ops.list_open_projects() return { projects = build_state().open_projects } end

function ops.file_exists(a)
  if a.kind == "template" then
    local p = template_path(a.name)
    return { exists = R.file_exists(p) or R.file_exists((p:gsub("%.RPP$", ".rpp"))) }
  elseif a.kind == "project" then
    return { exists = R.file_exists(a.name) }
  end
  return err("bad_args", "file_exists: kind must be template or project")
end

-- Folder for a project that has no file yet: reaper.ini "defsavepath" (Preferences > Project > default
-- project save path), else ~/Documents/REAPER Media. Reads reaper.ini as a plain file: no extra API call.
function ops.default_project_dir()
  local ini = read_file(R.GetResourcePath() .. "/reaper.ini")
  local dir = ini and ini:match("\n%s*defsavepath=([^\r\n]+)")
  if dir and dir ~= "" then return { dir = dir, source = "reaper.ini defsavepath" } end
  local home = os.getenv("HOME") or os.getenv("USERPROFILE")
  if not home then return err("not_found", "no default project folder: set default_project_dir in config.toml") end
  return { dir = home .. "/Documents/REAPER Media", source = "home folder fallback" }
end

-- `entries` keeps every format of every plugin as REAPER names it ("VST3: Pro-Q 3 (FabFilter)"); Python picks the
-- format and variant. `fx` is the older de-duplicated clean-name list, kept for older clients.
local installed_cache = nil
function ops.list_installed_fx()
  if not installed_cache then
    local seen, list, entries, i = {}, {}, {}, 0
    while true do
      local ok, name = R.EnumInstalledFX(i)
      if not ok then break end
      if i % 200 == 199 then write_heartbeat() end   -- 2000+ plugins take seconds: stay visibly alive
      local n = clean_fx_name(name)
      if n ~= "" then
        entries[#entries + 1] = name
        if not seen[n] then seen[n] = true; list[#list + 1] = n end
      end
      i = i + 1
    end
    installed_cache = { fx = list, entries = entries }
  end
  return installed_cache
end

-- Reading every param of a plugin that lacks Cockos VST extensions means writing 0.0 and 1.0 to each one
-- (display_range). So: names_only returns name + normalized value with no writes, and `params` (a list of
-- names) describes only those. Both absent = the old full probe, kept for ReaEQ-sized plugins and old clients.
function ops.get_fx_params(a)
  local trs, c, m = resolve_tracks({ a.guid })
  if not trs then return err(c, m) end
  local tr = trs[1]
  if a.fx_index < 0 or a.fx_index >= R.TrackFX_GetCount(tr) then return err("not_found", "fx not found") end
  local _, raw = R.TrackFX_GetFXName(tr, a.fx_index, "")
  local params = {}
  local fx = a.fx_index
  local want
  if type(a.params) == "table" and #a.params > 0 then
    want = {}
    for _, n in ipairs(a.params) do want[n] = true end
  end
  local eq = reaeq_params_view(tr, fx)
  if eq then
    if want then
      local keep = {}
      for _, p in ipairs(eq) do if want[p.name] then keep[#keep + 1] = p end end
      eq = keep
    end
    return { name = clean_fx_name(raw), params = eq }
  end
  for p = 0, R.TrackFX_GetNumParams(tr, fx) - 1 do
    local name = param_name(tr, fx, p)
    if want then
      if want[name] then params[#params + 1] = describe_param(tr, fx, p) end
    elseif a.names_only then
      params[#params + 1] = { name = name, norm = R.TrackFX_GetParamNormalized(tr, fx, p) }
    else
      params[#params + 1] = describe_param(tr, fx, p)
    end
  end
  return { name = clean_fx_name(raw), params = params }
end

-- transport / tracks ----------------------------------------------------------------------
-- REAPER can open a modal "save project" prompt when recording starts in a project with no file
-- (seen live in 7.58: CSurf_OnRecord did not return, the next request waited 5 s). A modal dialog freezes
-- the defer loop, so the script cannot close it. Refuse before calling anything that might open one.
-- Returns code, message when recording must be refused, else nothing.
local function unsaved_record_guard()
  if not project_saved(active_project()) then
    return "needs_save", "This project has no file yet. Save it first (say: save the project), then record."
  end
end

-- Stop. While recording, never use CSurf_OnStop: REAPER may show "save or delete this recording"
-- (Preferences > Recording), which blocks the script. Use "Stop (save all recorded media)" instead.
local function stop_transport()
  if (R.GetPlayState() & 4) ~= 0 then
    local id, c, m = need_action("stop_save")
    if not id then return c, m end
    R.Main_OnCommand(id, 0)
  else
    R.CSurf_OnStop()
  end
end

function ops.transport(a)
  local act, ps = a.action, R.GetPlayState()
  if act == "record" and (ps & 4) == 0 then
    local c, m = unsaved_record_guard()
    if c then return err(c, m) end
  end
  if act == "play" then
    if (ps & 1) == 0 or (ps & 2) ~= 0 then R.CSurf_OnPlay() end
  elseif act == "stop" then
    local c, m = stop_transport()
    if c then return err(c, m) end
  elseif act == "pause" then
    if (ps & 2) == 0 then R.CSurf_OnPause() end
  elseif act == "record" then
    if (ps & 4) == 0 then R.CSurf_OnRecord() end
  elseif act == "rewind" or act == "goto_start" then R.SetEditCurPos(0, true, true)
  elseif act == "goto_end" then R.SetEditCurPos(R.GetProjectLength(0), true, true)
  elseif act == "toggle_loop" then R.GetSetRepeat(2)       -- >1 = toggle (documented)
  else return err("bad_args", "transport: unknown action " .. tostring(act)) end
  update_recording()
  return { transport = transport_name() }
end

local TRACK_STATES = { mute = { "B_MUTE", 1 }, unmute = { "B_MUTE", 0 }, solo = { "I_SOLO", 1 },
                      unsolo = { "I_SOLO", 0 }, arm = { "I_RECARM", 1 }, disarm = { "I_RECARM", 0 } }

function ops.set_track_state(a)
  local kv = TRACK_STATES[a.state]
  if not kv then return err("bad_args", "set_track_state: unknown state " .. tostring(a.state)) end
  local trs, c, m = resolve_tracks(a.guids)
  if not trs then return err(c, m) end
  for _, tr in ipairs(trs) do R.SetMediaTrackInfo_Value(tr, kv[1], kv[2]) end
  return { changed = #trs }
end

function ops.set_track_volume(a)
  local guids = {}
  for _, e in ipairs(a.tracks) do guids[#guids + 1] = e.guid end
  local trs, c, m = resolve_tracks(guids)
  if not trs then return err(c, m) end
  for i, e in ipairs(a.tracks) do
    if type(e.db) ~= "number" then return err("bad_args", "set_track_volume: db must be a number") end
    R.SetMediaTrackInfo_Value(trs[i], "D_VOL", db_to_amp(math.max(-150, math.min(12, e.db))))
  end
  return { changed = #trs }
end

function ops.set_track_pan(a)
  local guids = {}
  for _, e in ipairs(a.tracks) do guids[#guids + 1] = e.guid end
  local trs, c, m = resolve_tracks(guids)
  if not trs then return err(c, m) end
  for i, e in ipairs(a.tracks) do
    if type(e.pan) ~= "number" then return err("bad_args", "set_track_pan: pan must be a number") end
    R.SetMediaTrackInfo_Value(trs[i], "D_PAN", math.max(-1, math.min(1, e.pan)))
  end
  return { changed = #trs }
end

function ops.select_tracks(a)
  local want = {}
  for _, g in ipairs(a.guids) do want[g] = true end
  local m = track_map(0)
  for g in pairs(want) do if not m[g] then return err("not_found", "track not found: " .. g) end end
  for g, tr in pairs(m) do R.SetTrackSelected(tr, want[g] == true) end
  return { changed = #a.guids }
end

function ops.record_arm(a)
  local trs, c, m = resolve_tracks(a.guids)
  if not trs then return err(c, m) end
  if a.exclusive then
    for i = 0, R.CountTracks(0) - 1 do R.SetMediaTrackInfo_Value(R.GetTrack(0, i), "I_RECARM", 0) end
  end
  for _, tr in ipairs(trs) do
    R.SetMediaTrackInfo_Value(tr, "I_RECARM", a.armed and 1 or 0)
    if a.input_monitor ~= nil then R.SetMediaTrackInfo_Value(tr, "I_RECMON", a.input_monitor and 1 or 0) end
  end
  return { changed = #trs }
end

-- markers -----------------------------------------------------------------------------------
local function find_marker(name)
  local list, i = {}, 0
  while true do
    local ret, isrgn, pos, _, nm, idx = R.EnumProjectMarkers3(0, i)
    if not ret or ret == 0 then break end
    if not isrgn then list[#list + 1] = { name = nm or "", pos = pos, idx = idx } end
    i = i + 1
  end
  local want = tostring(name or ""):lower()
  for _, mk in ipairs(list) do if mk.name:lower() == want then return mk, list end end
  for _, mk in ipairs(list) do if want ~= "" and mk.name:lower():find(want, 1, true) then return mk, list end end
  return nil, list
end

function ops.marker(a)
  local act = a.action
  if act == "add" then
    local pos = parse_position(a.position)
    if a.position ~= nil and a.position ~= "" and not pos then
      return err("bad_args", "marker: cannot read position " .. tostring(a.position))
    end
    pos = pos or R.GetCursorPosition()
    local _, list = find_marker("")
    local idx = R.AddProjectMarker2(0, false, pos, 0, a.name or ("Marker " .. (#list + 1)), -1, 0)
    if idx < 0 then return err("refused", "REAPER refused to add the marker") end
    return { markers = #list + 1 }
  elseif act == "next" or act == "prev" then
    local _, list = find_marker("")
    local cur, best = R.GetCursorPosition(), nil
    for _, mk in ipairs(list) do
      if act == "next" and mk.pos > cur + 0.001 and (not best or mk.pos < best) then best = mk.pos end
      if act == "prev" and mk.pos < cur - 0.001 and (not best or mk.pos > best) then best = mk.pos end
    end
    if not best then return err("not_found", "no marker") end
    R.SetEditCurPos(best, true, true)
    return { markers = #list }
  elseif act == "delete" or act == "goto" then
    local mk, list = find_marker(a.name)
    if not mk then return err("not_found", "marker not found") end
    if act == "delete" then R.DeleteProjectMarker(0, mk.idx, false) else R.SetEditCurPos(mk.pos, true, true) end
    return { markers = #list - (act == "delete" and 1 or 0) }
  elseif act == "rename" then
    if not a.name or a.name == "" then return err("bad_args", "marker rename needs a new name") end
    local mk, list = find_marker(a.position)      -- position carries the OLD name
    if not mk then return err("not_found", "marker not found") end
    R.SetProjectMarker3(0, mk.idx, false, mk.pos, 0, a.name, 0)
    return { markers = #list }
  end
  return err("bad_args", "marker: unknown action " .. tostring(act))
end

-- edit actions ------------------------------------------------------------------------------
local function selected_items()
  local out = {}
  for i = 0, R.CountMediaItems(0) - 1 do
    local it = R.GetMediaItem(0, i)
    if R.IsMediaItemSelected(it) then out[#out + 1] = it end
  end
  return out
end

function ops.edit_action(a)
  local act = a.action
  if act == "undo" then
    if R.Undo_DoUndo2(0) == 0 then return err("refused", "nothing to undo") end
  elseif act == "redo" then
    if R.Undo_DoRedo2(0) == 0 then return err("refused", "nothing to redo") end
  elseif act == "select_all" or act == "unselect_all" then
    for i = 0, R.CountTracks(0) - 1 do R.SetTrackSelected(R.GetTrack(0, i), act == "select_all") end
  elseif act == "save" then
    R.Main_SaveProject(0, false)
  elseif act == "split" then
    local pos, n = R.GetCursorPosition(), 0
    for _, it in ipairs(selected_items()) do
      local st = R.GetMediaItemInfo_Value(it, "D_POSITION")
      if pos > st and pos < st + R.GetMediaItemInfo_Value(it, "D_LENGTH") then
        R.SplitMediaItem(it, pos); n = n + 1
      end
    end
    if n == 0 then return err("refused", "no selected item under the edit cursor") end
  elseif act == "delete_selection" then
    local items = selected_items()
    if #items == 0 then return err("refused", "no items selected") end
    for _, it in ipairs(items) do R.DeleteTrackMediaItem(R.GetMediaItemTrack(it), it) end   -- items only, never media files
  else
    return err("bad_args", "edit_action: unknown action " .. tostring(act))
  end
  return {}
end

-- FX windows --------------------------------------------------------------------------------
-- REAPER's preference "Auto-float newly created FX windows" opens a window for every insert. We never change that
-- preference. A call may carry fx_window = "reaper" (leave what REAPER does), "never" (close what the call opened) or
-- "always" (float the new FX). Only windows and chains this call opened are closed, never one the owner had open.
-- Flags (ReaScript API): TrackFX_Show 0 = hide chain, 2 = hide floating window, 3 = show floating window;
-- TrackFX_GetChainVisible: -1 chain closed; TrackFX_GetFloatingWindow: nil when no floating window.
local FXW_MODES = { reaper = true, never = true, always = true }
local function fxw_mode(a, default)
  local m = a and a.fx_window
  if FXW_MODES[m] then return m end
  return default
end

local function fxw_before(tr)
  local s = { chain = R.TrackFX_GetChainVisible(tr), open = {} }
  for i = 0, R.TrackFX_GetCount(tr) - 1 do
    if R.TrackFX_GetFloatingWindow(tr, i) then s.open[R.TrackFX_GetFXGUID(tr, i)] = true end
  end
  return s
end

-- after the inserts: apply the mode to what is new since `before`
local function fxw_after(tr, before, mode)
  if mode == "reaper" then return end
  for i = 0, R.TrackFX_GetCount(tr) - 1 do
    local fl = R.TrackFX_GetFloatingWindow(tr, i)
    if not before.open[R.TrackFX_GetFXGUID(tr, i)] then
      if mode == "never" and fl then R.TrackFX_Show(tr, i, 2) end
      if mode == "always" and not fl then R.TrackFX_Show(tr, i, 3) end
    end
  end
  if mode == "never" and before.chain == -1 and R.TrackFX_GetChainVisible(tr) ~= -1 and R.TrackFX_GetCount(tr) > 0 then
    R.TrackFX_Show(tr, 0, 0)
  end
end

-- FX ----------------------------------------------------------------------------------------
function ops.add_fx(a)
  local trs, c, m = resolve_tracks({ a.guid })
  if not trs then return err(c, m) end
  local tr = trs[1]
  local inst = -1                                        -- always create a new instance, append
  if a.position == "start" then inst = -1000
  elseif a.position == "before_eq" then
    local eq = find_fx(tr, "ReaEQ")
    if eq then inst = -1000 - eq end
  end
  -- try the exact string REAPER listed ("VST3: Pro-Q 3 (FabFilter)"), then format + clean name, then clean name
  local tries = { a.fx }
  local prefix = tostring(a.fx):match("^(%w+):%s")
  if prefix and FX_PREFIX[prefix:upper()] then
    tries[#tries + 1] = prefix .. ": " .. clean_fx_name(a.fx)
    tries[#tries + 1] = clean_fx_name(a.fx)
  end
  local idx = -1
  local wmode = a.open_ui and "reaper" or fxw_mode(a, "reaper")
  local wbefore = fxw_before(tr)
  for _, name in ipairs(tries) do
    idx = R.TrackFX_AddByName(tr, name, false, inst)
    if idx >= 0 then break end
  end
  if idx < 0 then return err("not_found", "fx not found: " .. tostring(a.fx)) end
  fxw_after(tr, wbefore, wmode)
  if a.preset and a.preset ~= "" then R.TrackFX_SetPreset(tr, idx, a.preset) end
  if a.open_ui then R.TrackFX_Show(tr, idx, 3) end
  set_touched({ guid = a.guid, fx_index = idx })
  local _, real = R.TrackFX_GetFXName(tr, idx, "")
  return { fx_index = idx, real_name = real or "", offline = R.TrackFX_GetOffline(tr, idx) == true }
end

-- ReaEQ ---------------------------------------------------------------------------------------
-- ReaEQ does NOT expose band type or enabled as parameters. Its parameters are three per band
-- (frequency, gain, Q, in that order) followed by two more. Band type and enabled state are read
-- and written with TrackFX_Get/SetNamedConfigParm "BANDTYPEn" / "BANDENABLEDn" (n is 0-based).
-- Sources: ReaScript docs ("BANDTYPEx, BANDENABLEDx : band configuration [ReaEQ]"), and
-- Cockos forum t=236196 plus jcsteh/osara#543 for the type numbers below.
local EQ_TYPE_NUM = { lowshelf = 0, highshelf = 1, band = 2, lowpass = 3, highpass = 4, allpass = 5,
                      notch = 6, bandpass = 7 }
local EQ_TYPE_NAME = { [0] = "lowshelf", [1] = "highshelf", [2] = "band", [3] = "lowpass", [4] = "highpass",
                       [5] = "allpass", [6] = "notch", [7] = "bandpass", [8] = "band", [9] = "band" }
local EQ_KINDS = { "Freq", "Gain", "Q" }             -- position inside a band's three params

-- number of bands when `fx` is a ReaEQ, else nil
local function reaeq_bands(tr, fx)
  local _, raw = R.TrackFX_GetFXName(tr, fx, "")
  if norm_key(clean_fx_name(raw)) ~= "reaeq" then return nil end
  local ok = R.TrackFX_GetNamedConfigParm(tr, fx, "BANDTYPE0")
  if not ok then return nil end
  local n = (R.TrackFX_GetNumParams(tr, fx) - 2) // 3
  return n > 0 and n or nil
end

local function eq_band_param(band, kind)             -- band is 1-based, kind "Freq"/"Gain"/"Q"
  for i, k in ipairs(EQ_KINDS) do
    if k == kind then return (band - 1) * 3 + i - 1 end
  end
end

-- "Freq-Band 2" -> param index, for a ReaEQ (stable names regardless of how REAPER labels bands)
function reaeq_find_param(tr, fx, name)
  local kind, n = tostring(name):match("^(%a+)%-Band (%d+)$")
  if not kind then return nil end
  local bands = reaeq_bands(tr, fx)
  n = tonumber(n)
  if bands and n >= 1 and n <= bands then return eq_band_param(n, kind) end
  return nil
end

local function eq_type_of(tr, fx, i)                 -- i is 0-based
  local ok, v = R.TrackFX_GetNamedConfigParm(tr, fx, "BANDTYPE" .. i)
  return ok and tonumber(v) or nil
end

local function eq_enabled(tr, fx, i)
  local ok, v = R.TrackFX_GetNamedConfigParm(tr, fx, "BANDENABLED" .. i)
  if not ok then return nil end
  return tonumber(v) == 1
end

-- BANDENABLEDn works but may return false (jcsteh/osara#543, reaper-sdk#14), so read it back.
local function set_eq_enabled(tr, fx, i, on)
  R.TrackFX_SetNamedConfigParm(tr, fx, "BANDENABLED" .. i, on and "1" or "0")
  return eq_enabled(tr, fx, i) == on
end

-- get_fx_params view of a ReaEQ: "Freq-Band n" / "Gain-Band n" / "Q-Band n" for the real
-- parameters, plus "Type-Band n" and "Enabled-Band n" built from the named config values, so the
-- Python side can find "the high pass band" by type. 
function reaeq_params_view(tr, fx)
  local bands = reaeq_bands(tr, fx)
  if not bands then return nil end
  local out = {}
  for n = 1, bands do
    local t, en = eq_type_of(tr, fx, n - 1), eq_enabled(tr, fx, n - 1)
    out[#out + 1] = { name = "Enabled-Band " .. n, value = en and 1 or 0, min = 0, max = 1, norm = en and 1 or 0,
                      display = en and "On" or "Off", numeric = false }
    out[#out + 1] = { name = "Type-Band " .. n, value = EQ_TYPE_NAME[t] or tostring(t), min = 0, max = 1,
                      norm = t or 0, display = EQ_TYPE_NAME[t] or tostring(t), numeric = false }
    for _, kind in ipairs(EQ_KINDS) do
      local d = describe_param(tr, fx, eq_band_param(n, kind))
      d.name = kind .. "-Band " .. n
      out[#out + 1] = d
    end
  end
  return out
end

function ops.add_eq_band(a)
  local trs, c, m = resolve_tracks({ a.guid })
  if not trs then return err(c, m) end
  local tr = trs[1]
  local fx = find_fx(tr, a.fx or "ReaEQ")
  if not fx then return err("not_found", (a.fx or "ReaEQ") .. " not on track") end
  local bands = reaeq_bands(tr, fx)
  if not bands then return err("refused", tostring(a.fx or "ReaEQ") .. " is not a ReaEQ (no BANDTYPE0 setting)") end
  local want = EQ_TYPE_NUM[norm_key(a.band_type)]
  if not want then
    local names = {}
    for k in pairs(EQ_TYPE_NUM) do names[#names + 1] = k end
    table.sort(names)
    return err("refused", "band type '" .. tostring(a.band_type) .. "' not one of: " .. table.concat(names, ", "))
  end
  -- Pick a band: a disabled one, else try to create a new one, else reuse a flat (0 dB) enabled one.
  local band, how = nil, "free"
  for i = 0, bands - 1 do
    if eq_enabled(tr, fx, i) == false then band = i; break end
  end
  if not band then
    local before = R.TrackFX_GetNumParams(tr, fx)
    R.TrackFX_SetNamedConfigParm(tr, fx, "BANDENABLED" .. bands, "1")
    if R.TrackFX_GetNumParams(tr, fx) > before then band, how = bands, "new" end
  end
  if not band then
    -- a shelf/band at 0 dB does nothing, so it is safe to repurpose (a fresh ReaEQ has 4 of them)
    local GAIN_TYPES = { [0] = true, [1] = true, [2] = true, [8] = true, [9] = true }
    for i = 0, bands - 1 do
      local _, g = R.TrackFX_GetFormattedParamValue(tr, fx, eq_band_param(i + 1, "Gain"), "")
      local gv = parse_display(g or "")
      if GAIN_TYPES[eq_type_of(tr, fx, i)] and gv and math.abs(gv) < 0.05 then band, how = i, "reused"; break end
    end
  end
  if not band then return err("no_free_band", "all ReaEQ bands are in use (none is a flat 0 dB band)") end
  if not (R.TrackFX_SetNamedConfigParm(tr, fx, "BANDTYPE" .. band, tostring(want)) or eq_type_of(tr, fx, band) == want) then
    return err("refused", "ReaEQ did not accept BANDTYPE" .. band)
  end
  if eq_type_of(tr, fx, band) ~= want then
    return err("refused", "ReaEQ band type read back as " .. tostring(eq_type_of(tr, fx, band)) .. ", wanted " .. want)
  end
  local applied = {}
  -- shortcut: ReaEQ has no slope control (a high pass is a fixed 12 dB/oct), so slope_db_oct is reported, not applied.
  local specs = { { "Freq", "freq", a.freq_hz }, { "Gain", "gain", a.gain_db }, { "Q", "q", a.q } }
  for _, spec in ipairs(specs) do
    if spec[3] ~= nil then
      local r, c2, m2 = set_param_value(tr, fx, eq_band_param(band + 1, spec[1]), spec[3])
      if not r then return err(c2, m2) end
      applied[spec[2]] = r.display
    end
  end
  if a.slope_db_oct ~= nil then applied.slope = "not applied: ReaEQ has no slope control" end
  if not set_eq_enabled(tr, fx, band, true) then return err("refused", "ReaEQ band " .. (band + 1) .. " did not enable") end
  set_touched({ guid = a.guid, fx_index = fx })
  return { fx_index = fx, band = band + 1, band_how = how, applied = applied }
end

function ops.set_fx_param(a)
  local trs, c, m = resolve_tracks({ a.guid })
  if not trs then return err(c, m) end
  local tr = trs[1]
  if a.fx_index < 0 or a.fx_index >= R.TrackFX_GetCount(tr) then return err("not_found", "fx not found") end
  if type(a.display) == "string" then            -- an enum by its shown text ("bell", "vocal"): scan 0..1, pick the best match
    local p = find_param(tr, a.fx_index, a.param)
    if not p then return err("not_found", "param not found") end
    local want, best, bestscore = a.display:lower(), nil, 0
    for k = 0, 64 do
      local txt = display_at(tr, a.fx_index, p, k / 64):lower()
      local score = (txt == want) and 3 or (txt:sub(1, #want) == want) and 2 or (txt:find(want, 1, true) and 1) or 0
      if score > bestscore then best, bestscore = k / 64, score end
    end
    if not best then return err("not_found", "no setting of " .. tostring(a.param) .. " reads " .. a.display) end
    R.TrackFX_SetParamNormalized(tr, a.fx_index, p, best)
    local _, disp = R.TrackFX_GetFormattedParamValue(tr, a.fx_index, p, "")
    set_touched({ guid = a.guid, fx_index = a.fx_index })
    return { display = disp or "" }
  end
  if type(a.value) ~= "number" then return err("bad_args", "set_fx_param: value must be a number") end
  local en_band = tostring(a.param):match("^Enabled%-Band (%d+)$")   -- ReaEQ named config, not a param
  if en_band and reaeq_bands(tr, a.fx_index) then
    local on = a.value >= 0.5
    if not set_eq_enabled(tr, a.fx_index, tonumber(en_band) - 1, on) then return err("refused", "band did not change") end
    return { display = on and "On" or "Off" }
  end
  local p = find_param(tr, a.fx_index, a.param)
  if not p then return err("not_found", "param not found") end
  local r, c2, m2 = set_param_value(tr, a.fx_index, p, a.value)
  if not r then return err(c2, m2) end
  return { display = r.display }
end

-- recording ---------------------------------------------------------------------------------
function ops.record_control(a)
  local act = a.action
  local ps = R.GetPlayState()
  if act == "start" then
    if (ps & 4) == 0 then
      local c, m = unsaved_record_guard()
      if c then return err(c, m) end
      R.CSurf_OnRecord()
    end
  elseif act == "pause" then
    if (ps & 2) == 0 then R.CSurf_OnPause() end
  elseif act == "stop_save" then
    local c, m = stop_transport()
    if c then return err(c, m) end
  elseif act == "stop_discard" then
    if (ps & 4) ~= 0 then
      local id, c, m = need_action("stop_delete")
      if not id then return err(c, m) end
      R.Main_OnCommand(id, 0)
      rec.last_take = nil
    else
      R.CSurf_OnStop()          -- not recording: no prompt possible
    end
  else
    return err("bad_args", "record_control: unknown action " .. tostring(act))
  end
  update_recording()
  return { transport = transport_name() }
end

function ops.delete_last_recording(a)
  local ps = R.GetPlayState()
  if (ps & 4) ~= 0 then
    local id, c, m = need_action("stop_delete")
    if not id then return err(c, m) end
    R.Main_OnCommand(id, 0)
    update_recording()
    rec.last_take = nil
  else
    local take = rec.last_take
    if not take then return err("not_found", "no take") end
    local scope_sel = (a.scope == "last_take")
    local only = nil
    if scope_sel then
      only = {}
      for i = 0, R.CountTracks(0) - 1 do
        local tr = R.GetTrack(0, i)
        if R.GetMediaTrackInfo_Value(tr, "I_SELECTED") > 0 then only[R.GetTrackGUID(tr)] = true end
      end
      if next(only) == nil then
        return err("bad_args", "scope last_take needs a selected track; use last_take_all_tracks")
      end
    end
    local want = {}
    for _, g in ipairs(take.items) do want[g] = true end
    local deleted = 0
    for i = 0, R.CountTracks(0) - 1 do
      local tr = R.GetTrack(0, i)
      if not only or only[R.GetTrackGUID(tr)] then
        for j = R.CountTrackMediaItems(tr) - 1, 0, -1 do
          local it = R.GetTrackMediaItem(tr, j)
          if want[item_guid(it)] then
            R.DeleteTrackMediaItem(tr, it)         -- the item only; media files stay on disk
            deleted = deleted + 1
          end
        end
      end
    end
    if deleted == 0 then rec.last_take = nil; return err("not_found", "no take") end
    if not only then rec.last_take = nil end
  end
  if a.redo then
    local c, m = unsaved_record_guard()
    if c then return err(c, m) end
    R.CSurf_OnRecord()
  end
  update_recording()
  return { transport = transport_name() }
end

function ops.set_metronome(a)
  local id, c, m = need_action("metronome")
  if not id then return err(c, m) end
  local state = R.GetToggleCommandState(id)
  if state < 0 then return err("refused", "metronome action is not a toggle in this REAPER version") end
  local want = a.on and 1 or 0
  if state ~= want then R.Main_OnCommand(id, 0) end
  return { on = R.GetToggleCommandState(id) == 1, count_in_applied = false }
end

-- files -------------------------------------------------------------------------------------
function ops.save_template(a)
  if type(a.name) ~= "string" or a.name == "" then return err("bad_args", "save_template: name required") end
  local path = template_path(a.name)
  if (R.file_exists(path)) and not a.overwrite then return err("exists", a.name) end
  R.RecursiveCreateDirectory(dirname(path), 0)
  R.Main_SaveProjectEx(0, path, 0)          -- options 0: write a copy, keep the current project path
  if not R.file_exists(path) then return err("refused", "REAPER did not write " .. path) end
  return { name = a.name, path = path, media_copied = false }
end

function ops.save_as(a)
  if not has_rpp_ext(a.path) then return err("bad_args", "save_as: path must end in .RPP") end
  if not is_abs(a.path) then return err("bad_args", "save_as: path must be absolute, got " .. a.path) end
  if R.file_exists(a.path) then return err("exists", a.path) end    -- never overwrite
  local d = dirname(a.path)
  if d and d ~= "" then R.RecursiveCreateDirectory(d, 0) end
  -- Step 1: write a copy only (option 0). It never changes the project path, so a failure leaves nothing renamed.
  R.Main_SaveProjectEx(0, a.path, 0)
  if not R.file_exists(a.path) then return err("refused", "REAPER did not write " .. a.path) end
  if not a.copy_only then
    -- Step 2: only now make it the project file (&8). The file exists, so this cannot leave a bad path behind.
    R.Main_SaveProjectEx(0, a.path, 8)
    if active_project().path ~= a.path then
      return err("refused", "REAPER wrote " .. a.path .. " but did not make it the open project (path is '" ..
                 active_project().path .. "')")
    end
  end
  return { path = a.path }
end

function ops.open_project_in_tab(a)
  if not has_rpp_ext(a.path) then return err("bad_args", "open_project_in_tab: path must end in .RPP") end
  if not R.file_exists(a.path) then return err("not_found", a.path) end
  local id, c, m = need_action("new_tab")
  if not id then return err(c, m) end
  R.Main_OnCommand(id, 0)                           -- new empty tab, so the open does not replace the current one
  R.Main_openProject("noprompt:" .. a.path)
  local p = active_project()
  return { guid = project_guid(p), path = p.path }
end

-- cross-project FX copy ---------------------------------------------------------------------
local function find_track_anywhere(guid, prefer_proj)
  local order = { prefer_proj }
  for _, p in ipairs(all_projects()) do order[#order + 1] = p.proj end
  for _, proj in ipairs(order) do
    local tr = track_map(proj)[guid]
    if tr then return tr, proj end
  end
  return nil
end

-- FXCHAIN block of a track chunk (exact "<FXCHAIN" line up to its matching ">")
local function fxchain_block(chunk)
  local lines, out, depth, on = {}, {}, 0, false
  for line in (chunk .. "\n"):gmatch("(.-)\r?\n") do lines[#lines + 1] = line end
  for _, line in ipairs(lines) do
    if not on and line:match("^%s*<FXCHAIN%s*$") then on, depth = true, 0 end
    if on then
      out[#out + 1] = line
      if line:match("^%s*<") then depth = depth + 1 elseif line:match("^%s*>%s*$") then depth = depth - 1 end
      if depth == 0 then break end
    end
  end
  return #out > 0 and table.concat(out, "\n") or nil
end

local function replace_fxchain(chunk, block)
  local lines, out, depth, skipping, placed = {}, {}, 0, false, false
  for line in (chunk .. "\n"):gmatch("(.-)\r?\n") do lines[#lines + 1] = line end
  while #lines > 0 and lines[#lines] == "" do lines[#lines] = nil end
  for i, line in ipairs(lines) do
    if not skipping and line:match("^%s*<FXCHAIN%s*$") then
      skipping, depth = true, 0
    end
    if skipping then
      if line:match("^%s*<") then depth = depth + 1 elseif line:match("^%s*>%s*$") then depth = depth - 1 end
      if depth == 0 then skipping = false; out[#out + 1] = block; placed = true end
    else
      if not placed and (line:match("^%s*<ITEM") or i == #lines) then out[#out + 1] = block; placed = true end
      out[#out + 1] = line
    end
  end
  return table.concat(out, "\n") .. "\n"
end

function ops.copy_fx(a)
  local target
  for _, p in ipairs(all_projects()) do if project_guid(p) == a.target_project then target = p end end
  if not target then return err("not_found", "target project not open") end
  local src_proj = active_project().proj
  local copied, via_chunk = 0, 0
  for _, pr in ipairs(a.pairs) do
    local src = find_track_anywhere(pr.src, src_proj)
    local dst = track_map(target.proj)[pr.dst]
    if not src or not dst then return err("not_found", "pair track missing") end
    if a.replace_existing then
      for i = R.TrackFX_GetCount(dst) - 1, 0, -1 do R.TrackFX_Delete(dst, i) end
    end
    local n = R.TrackFX_GetCount(src)
    local before = R.TrackFX_GetCount(dst)
    local wbefore = fxw_before(dst)
    for i = 0, n - 1 do R.TrackFX_CopyToTrack(src, i, dst, R.TrackFX_GetCount(dst), false) end
    fxw_after(dst, wbefore, fxw_mode(a, #a.pairs > 1 and "never" or "reaper"))
    if n > 0 and R.TrackFX_GetCount(dst) - before < n then
      -- shortcut: CopyToTrack did not work across projects here. Fall back to moving the
      -- FXCHAIN block through track state chunks (only when dst has no FX to merge with).
      if R.TrackFX_GetCount(dst) ~= 0 then
        return err("refused", "cross-project FX copy failed and destination already has FX")
      end
      local _, sc = R.GetTrackStateChunk(src, "", false)
      local _, dc = R.GetTrackStateChunk(dst, "", false)
      local block = sc and fxchain_block(sc)
      if not block or not dc or not R.SetTrackStateChunk(dst, replace_fxchain(dc, block), false) then
        return err("refused", "cross-project FX copy failed")
      end
      via_chunk = via_chunk + 1
    end
    copied = copied + n
  end
  return { fx_copied = copied, via_chunk = via_chunk }
end

-- organize ----------------------------------------------------------------------------------
local function index_of(tr)
  return math.floor(R.GetMediaTrackInfo_Value(tr, "IP_TRACKNUMBER")) - 1
end

function ops.apply_organization(a)
  local m = track_map(0)
  local count, seen = R.CountTracks(0), {}
  for _, e in ipairs(a.order) do
    if e.guid then
      if not m[e.guid] then return err("not_found", "track not found: " .. e.guid) end
      if seen[e.guid] then return err("bad_args", "track listed twice: " .. e.guid) end
      seen[e.guid] = true
    elseif type(e.new_folder) ~= "string" then
      return err("bad_args", "each order entry needs guid or new_folder")
    end
  end
  for g in pairs(m) do
    if not seen[g] then return err("bad_args", "order must list every existing track; missing " .. g) end
  end
  local entries = {}
  for pos, e in ipairs(a.order) do
    local i = pos - 1
    local tr
    if e.guid then
      tr = m[e.guid]
      if index_of(tr) ~= i then
        for k = 0, R.CountTracks(0) - 1 do R.SetTrackSelected(R.GetTrack(0, k), false) end
        R.SetTrackSelected(tr, true)
        R.ReorderSelectedTracks(i, 0)               -- before track index i, as a normal (non-child) track
      end
    else
      R.InsertTrackAtIndex(i, false)
      tr = R.GetTrack(0, i)
      R.GetSetMediaTrackInfo_String(tr, "P_NAME", e.new_folder, true)
    end
    entries[#entries + 1] = { tr = tr, e = e }
  end
  for _, x in ipairs(entries) do
    R.SetMediaTrackInfo_Value(x.tr, "I_FOLDERDEPTH", x.e.depth or 0)
    if x.e.color then
      local c = math.floor(x.e.color)
      R.SetMediaTrackInfo_Value(x.tr, "I_CUSTOMCOLOR", R.ColorToNative((c >> 16) & 255, (c >> 8) & 255, c & 255) | 0x1000000)
    end
  end
  for _, x in ipairs(entries) do R.SetTrackSelected(x.tr, false) end
  R.TrackList_AdjustWindows(false)
  R.UpdateArrange()
  if R.CountTracks(0) ~= #a.order then return err("refused", "track count changed unexpectedly") end
  return { tracks = #a.order }
end

------------------------------------------------------------------------------------------
-- batch 1 ops (research/REAPER_CAPABILITIES.md section 13): reads, sends, fx enable, loop, goto,
-- track create/rename/color, clear states, phase/width, fx wet, where is the input, sidechain.
------------------------------------------------------------------------------------------
local function one_track(guid)
  local trs, c, m = resolve_tracks({ guid })
  if not trs then return nil, c, m end
  return trs[1]
end

local function color_arg(rgb)
  if rgb == nil then return nil end
  if type(rgb) ~= "table" or type(rgb.r) ~= "number" or type(rgb.g) ~= "number" or type(rgb.b) ~= "number" then
    return nil, "bad_args", "color must be {r,g,b}"
  end
  return R.ColorToNative(math.floor(rgb.r), math.floor(rgb.g), math.floor(rgb.b)) | 0x1000000
end

local function track_name_of(tr)
  local _, n = R.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
  return n or ""
end

-- sends -------------------------------------------------------------------------------
local SEND_MODE = { post = 0, pre_fx = 1, post_fx = 3 }
local SEND_MODE_NAME = { [0] = "post", [1] = "pre_fx", [2] = "post_fx", [3] = "post_fx", [8] = "pre_receive" }

-- guid of a send's destination. P_DESTTRACK comes back as a track in Lua; if a build returns a number instead,
-- fall back to the destination's name (unique names only).
local function send_dest_guid(tr, i)
  local d = R.GetTrackSendInfo_Value(tr, 0, i, "P_DESTTRACK")
  if type(d) ~= "number" and d ~= nil then return R.GetTrackGUID(d) end
  local _, nm = R.GetTrackSendName(tr, i)
  for _, t in pairs(track_map(0)) do
    if track_name_of(t) == nm then return R.GetTrackGUID(t) end
  end
  return nil
end

local function find_send(src, dest_guid)
  for i = 0, R.GetTrackNumSends(src, 0) - 1 do
    if send_dest_guid(src, i) == dest_guid then return i end
  end
  return nil
end

local function sends_of(tr)
  local out = {}
  for i = 0, R.GetTrackNumSends(tr, 0) - 1 do
    local _, nm = R.GetTrackSendName(tr, i)
    out[#out + 1] = {
      index = i, dest = nm or "", dest_guid = send_dest_guid(tr, i),
      db = round(amp_to_db(R.GetTrackSendInfo_Value(tr, 0, i, "D_VOL")), 2),
      mode = SEND_MODE_NAME[math.floor(R.GetTrackSendInfo_Value(tr, 0, i, "I_SENDMODE"))] or "post",
      dst_chan = math.floor(R.GetTrackSendInfo_Value(tr, 0, i, "I_DSTCHAN")) & 1023,
    }
  end
  return out
end

function ops.set_send(a)
  if type(a.sources) ~= "table" or #a.sources == 0 then return err("bad_args", "set_send: sources must be a list") end
  if a.db ~= nil and type(a.db) ~= "number" then return err("bad_args", "set_send: db must be a number") end
  if a.mode ~= nil and SEND_MODE[a.mode] == nil then return err("bad_args", "set_send: mode must be post, pre_fx or post_fx") end
  local srcs, c, m = resolve_tracks(a.sources)
  if not srcs then return err(c, m) end
  local dst, c2, m2 = one_track(a.dest)
  if not dst then return err(c2, m2) end
  for _, s in ipairs(srcs) do
    if s == dst then return err("bad_args", "a track cannot send to itself") end
  end
  local out = {}
  for _, src in ipairs(srcs) do
    local idx, created = find_send(src, a.dest), false
    if not idx then
      if a.create == false then return err("not_found", "no send from " .. track_name_of(src) .. " to " .. track_name_of(dst)) end
      idx = R.CreateTrackSend(src, dst)
      if idx < 0 then return err("refused", "REAPER would not create the send") end
      created = true
    end
    if a.db ~= nil then R.SetTrackSendInfo_Value(src, 0, idx, "D_VOL", db_to_amp(a.db)) end
    if a.mode ~= nil then R.SetTrackSendInfo_Value(src, 0, idx, "I_SENDMODE", SEND_MODE[a.mode]) end
    out[#out + 1] = { track = track_name_of(src), send_index = idx, created = created,
                      db = round(amp_to_db(R.GetTrackSendInfo_Value(src, 0, idx, "D_VOL")), 2) }
  end
  return { sends = out, dest = track_name_of(dst) }
end

-- fx on/off, wet ------------------------------------------------------------------------
function ops.fx_enable(a)
  local tr, c, m = one_track(a.guid)
  if not tr then return err(c, m) end
  if type(a.fx_index) ~= "number" or a.fx_index < 0 or a.fx_index >= R.TrackFX_GetCount(tr) then return err("not_found", "fx not found") end
  local cur = R.TrackFX_GetEnabled(tr, a.fx_index)
  local want = a.enabled
  if want == nil then want = not cur end
  R.TrackFX_SetEnabled(tr, a.fx_index, want)
  return { enabled = R.TrackFX_GetEnabled(tr, a.fx_index), was = cur }
end

function ops.set_fx_mix(a)
  local tr, c, m = one_track(a.guid)
  if not tr then return err(c, m) end
  if type(a.fx_index) ~= "number" or a.fx_index < 0 or a.fx_index >= R.TrackFX_GetCount(tr) then return err("not_found", "fx not found") end
  if type(a.wet_percent) ~= "number" then return err("bad_args", "set_fx_mix: wet_percent must be a number") end
  local p = R.TrackFX_GetParamFromIdent(tr, a.fx_index, ":wet")
  if p < 0 then return err("not_found", "this plugin has no wet control") end
  R.TrackFX_SetParamNormalized(tr, a.fx_index, p, math.max(0, math.min(100, a.wet_percent)) / 100)
  local _, disp = R.TrackFX_GetFormattedParamValue(tr, a.fx_index, p, "")
  return { wet_percent = round(R.TrackFX_GetParamNormalized(tr, a.fx_index, p) * 100, 1), display = disp or "" }
end

-- time: loop, goto ------------------------------------------------------------------------
local function find_named(name)
  local want, list, i = tostring(name or ""):lower(), {}, 0
  while true do
    local ret, isrgn, pos, rgnend, nm = R.EnumProjectMarkers3(0, i)
    if not ret or ret == 0 then break end
    list[#list + 1] = { name = nm or "", pos = pos, rgnend = rgnend, isrgn = isrgn }
    i = i + 1
  end
  for _, e in ipairs(list) do if e.name:lower() == want then return e, list end end
  for _, e in ipairs(list) do if want ~= "" and e.name:lower():find(want, 1, true) then return e, list end end
  return nil, list
end

-- {seconds=} | {bar=,beat=} | {marker=} -> seconds
local function resolve_pos(p)
  if type(p) ~= "table" then return nil, "bad_args", "position must be an object" end
  if type(p.seconds) == "number" then return math.max(0, p.seconds) end
  if type(p.bar) == "number" then
    local beat = type(p.beat) == "number" and p.beat or 1
    return R.parse_timestr_pos(string.format("%d.%d.0", math.floor(p.bar), math.floor(beat)), 2)
  end
  if type(p.marker) == "string" then
    local e = find_named(p.marker)
    if not e then return nil, "not_found", "no marker or region called " .. p.marker end
    return e.pos
  end
  return nil, "bad_args", "position needs seconds, bar or marker"
end

function ops.set_loop(a)
  local s, e
  if a.region_or_marker and a.region_or_marker ~= "" then
    local item, list = find_named(a.region_or_marker)
    if not item then return err("not_found", "no marker or region called " .. a.region_or_marker) end
    s = item.pos
    if item.isrgn then e = item.rgnend
    else                                            -- marker: loop to the next marker or region start, else the project end
      e = R.GetProjectLength(0)
      for _, o in ipairs(list) do if o.pos > s + 0.001 and o.pos < e then e = o.pos end end
    end
  else
    local c, m
    s, c, m = resolve_pos(a.start)
    if not s then return err(c, m) end
    e, c, m = resolve_pos(a["end"])
    if not e then return err(c, m) end
  end
  if e <= s then return err("bad_args", "the loop end must be after its start") end
  R.GetSet_LoopTimeRange2(0, true, true, s, e, false)
  R.GetSetRepeatEx(0, a.enable == false and 0 or 1)
  return { start = round(s, 3), ["end"] = round(e, 3), repeat_on = R.GetSetRepeatEx(0, -1) == 1 }
end

function ops.clear_loop(_)
  R.GetSet_LoopTimeRange2(0, true, true, 0, 0, false)
  R.GetSetRepeatEx(0, 0)
  return { cleared = true }
end

function ops.goto_position(a)
  if transport_name() == "recording" then return err("refused", "recording is running") end
  local t
  if type(a.relative_bars) == "number" then
    local _, _, cml, fullbeats = R.TimeMap2_timeToBeats(0, R.GetCursorPosition())
    t = R.TimeMap2_beatsToTime(0, fullbeats + a.relative_bars * cml)
  elseif a.marker and a.marker ~= "" then
    local e = find_named(a.marker)
    if not e then return err("not_found", "no marker or region called " .. a.marker) end
    t = e.pos
  else
    local c, m
    t, c, m = resolve_pos(a.position)
    if not t then return err(c, m) end
  end
  t = math.max(0, t)
  R.SetEditCurPos2(0, t, true, a.play == true)
  if a.play == true and transport_name() ~= "playing" then R.CSurf_OnPlay() end
  return { time = round(t, 3) }
end

-- tracks ------------------------------------------------------------------------------
function ops.create_track(a)
  local count = type(a.count) == "number" and math.floor(a.count) or 1
  if count < 1 or count > 16 then return err("bad_args", "create_track: count must be 1 to 16") end
  local color, c, m = color_arg(a.color)
  if a.color ~= nil and not color then return err(c, m) end
  local at = R.CountTracks(0)
  if a.after then
    local after, c2, m2 = one_track(a.after)
    if not after then return err(c2, m2) end
    at = math.floor(R.GetMediaTrackInfo_Value(after, "IP_TRACKNUMBER"))      -- 1-based number = 0-based index of the next slot
  end
  local out = {}
  for k = 1, count do
    R.InsertTrackAtIndex(at + k - 1, true)
    local tr = R.GetTrack(0, at + k - 1)
    if a.name and a.name ~= "" then
      R.GetSetMediaTrackInfo_String(tr, "P_NAME", count > 1 and (a.name .. " " .. k) or a.name, true)
    end
    if color then R.SetMediaTrackInfo_Value(tr, "I_CUSTOMCOLOR", color) end
    out[#out + 1] = { guid = R.GetTrackGUID(tr), name = track_name_of(tr) }
  end
  R.TrackList_AdjustWindows(false)
  return { tracks = out }
end

function ops.rename_track(a)
  local tr, c, m = one_track(a.guid)
  if not tr then return err(c, m) end
  if type(a.name) ~= "string" or a.name == "" then return err("bad_args", "rename_track: name is empty") end
  local old = track_name_of(tr)
  R.GetSetMediaTrackInfo_String(tr, "P_NAME", a.name, true)
  return { old = old, name = track_name_of(tr) }
end

function ops.color_track(a)
  local trs, c, m = resolve_tracks(a.guids)
  if not trs then return err(c, m) end
  local color, c2, m2 = color_arg(a.rgb)
  if a.rgb ~= nil and not color then return err(c2, m2) end
  for _, tr in ipairs(trs) do R.SetMediaTrackInfo_Value(tr, "I_CUSTOMCOLOR", color or 0) end
  R.UpdateArrange()
  return { tracks = #trs }
end

function ops.clear_states(a)
  local kind = a.kind
  if kind ~= "solo" and kind ~= "mute" and kind ~= "arm" then return err("bad_args", "clear_states: kind must be solo, mute or arm") end
  if transport_name() == "recording" and kind == "arm" then return err("refused", "recording is running") end
  if a.guids == nil then
    if kind == "solo" then R.SoloAllTracks(0) elseif kind == "mute" then R.MuteAllTracks(false) else R.ClearAllRecArmed() end
    return { scope = "all" }
  end
  local trs, c, m = resolve_tracks(a.guids)
  if not trs then return err(c, m) end
  local key = kind == "solo" and "I_SOLO" or kind == "mute" and "B_MUTE" or "I_RECARM"
  for _, tr in ipairs(trs) do R.SetMediaTrackInfo_Value(tr, key, 0) end
  return { scope = "tracks", tracks = #trs }
end

function ops.set_phase_width(a)
  local trs, c, m = resolve_tracks(a.guids)
  if not trs then return err(c, m) end
  if a.width ~= nil and type(a.width) ~= "number" then return err("bad_args", "width must be a number") end
  local out = {}
  for _, tr in ipairs(trs) do
    if a.invert ~= nil then R.SetMediaTrackInfo_Value(tr, "B_PHASE", a.invert and 1 or 0) end
    if a.width ~= nil then R.SetMediaTrackInfo_Value(tr, "D_WIDTH", math.max(-1, math.min(1, a.width))) end
    out[#out + 1] = { track = track_name_of(tr), phase_inverted = R.GetMediaTrackInfo_Value(tr, "B_PHASE") > 0,
                      width = round(R.GetMediaTrackInfo_Value(tr, "D_WIDTH"), 3) }
  end
  return { tracks = out }
end

-- reads -------------------------------------------------------------------------------
-- I_RECINPUT decoding follows the ReaScript docs for GetMediaTrackInfo_Value.
local function input_of(tr)
  local v = math.floor(R.GetMediaTrackInfo_Value(tr, "I_RECINPUT"))
  local info = { value = v, monitor = math.floor(R.GetMediaTrackInfo_Value(tr, "I_RECMON")) }
  if v < 0 then
    info.kind = "none"
  elseif (v & 4096) ~= 0 then
    info.kind, info.midi_channel, info.midi_device = "midi", v & 31, (v >> 5) & 63
  else
    local ch = v & 1023
    info.channel = ch + 1
    info.names = { R.GetInputChannelName(ch) or "" }
    if (v & 2048) ~= 0 then
      info.kind, info.count = "multi", math.floor(R.GetMediaTrackInfo_Value(tr, "I_NCHAN"))
    elseif (v & 1024) ~= 0 then
      info.kind, info.count = "stereo", 2
      info.names[2] = R.GetInputChannelName(ch + 1) or ""
    else
      info.kind, info.count = "mono", 1
    end
  end
  return info
end

local function audio_in_device()
  local ok, dev = R.GetAudioDeviceInfo("IDENT_IN")
  if ok and dev and dev ~= "" then return dev end
  return nil
end

-- The audio device REAPER has open (Preferences > Audio > Device): the voice loop opens the same one for the microphone.
-- GetAudioDeviceInfo attributes MODE, IDENT_IN, IDENT_OUT, BSIZE, SRATE, BPS; false when the device is not open.
function ops.audio_device(_)
  local function attr(name)
    local ok, v = R.GetAudioDeviceInfo(name)
    if ok and v and v ~= "" then return v end
    return nil
  end
  return { input = attr("IDENT_IN"), output = attr("IDENT_OUT"), srate = tonumber(attr("SRATE")),
           bsize = tonumber(attr("BSIZE")), open = attr("IDENT_IN") ~= nil or attr("IDENT_OUT") ~= nil }
end

function ops.input_info(a)
  local trs = {}
  if type(a.guids) == "table" then
    local t, c, m = resolve_tracks(a.guids)
    if not t then return err(c, m) end
    trs = t
  else
    for i = 0, R.CountTracks(0) - 1 do
      local tr = R.GetTrack(0, i)
      if a.scope ~= "armed" or R.GetMediaTrackInfo_Value(tr, "I_RECARM") > 0 then trs[#trs + 1] = tr end
    end
  end
  local out = {}
  for _, tr in ipairs(trs) do
    local info = input_of(tr)
    info.guid, info.name = R.GetTrackGUID(tr), track_name_of(tr)
    out[#out + 1] = info
  end
  return { device = audio_in_device(), tracks = out }
end

function ops.describe_track(a)
  local tr, c, m = one_track(a.guid)
  if not tr then return err(c, m) end
  local fx = {}
  for i = 0, R.TrackFX_GetCount(tr) - 1 do
    local _, raw = R.TrackFX_GetFXName(tr, i, "")
    fx[#fx + 1] = { index = i, name = clean_fx_name(raw), enabled = R.TrackFX_GetEnabled(tr, i) }
  end
  local e = track_entry(tr, math.floor(R.GetMediaTrackInfo_Value(tr, "IP_TRACKNUMBER")))
  e.fx = fx
  e.sends = sends_of(tr)
  e.receives = R.GetTrackNumSends(tr, -1)
  e.input = input_of(tr)
  e.device = audio_in_device()
  e.automation = math.floor(R.GetTrackAutomationMode(tr))
  e.phase_inverted = R.GetMediaTrackInfo_Value(tr, "B_PHASE") > 0
  e.width = round(R.GetMediaTrackInfo_Value(tr, "D_WIDTH"), 3)
  e.nchan = math.floor(R.GetMediaTrackInfo_Value(tr, "I_NCHAN"))
  return e
end

function ops.get_tempo(_)
  local num, den, bpm = R.TimeMap_GetTimeSigAtTime(0, R.GetCursorPosition())
  return { bpm = round(bpm, 3), project_bpm = round(R.Master_GetTempo(), 3), num = num, den = den }
end

function ops.list_markers(_)
  local out, i = {}, 0
  while true do
    local ret, isrgn, pos, rgnend, name, idx = R.EnumProjectMarkers3(0, i)
    if not ret or ret == 0 then break end
    out[#out + 1] = { name = name or "", pos = round(pos, 3), ["end"] = isrgn and round(rgnend, 3) or nil,
                      region = isrgn and true or false, number = idx }
    i = i + 1
  end
  return { markers = out }
end

-- Channel count of what the track records: its first item's source, else its record input.
function ops.track_channels(a)
  local tr, c, m = one_track(a.guid)
  if not tr then return err(c, m) end
  for i = 0, R.CountTrackMediaItems(tr) - 1 do
    local take = R.GetActiveTake(R.GetTrackMediaItem(tr, i))
    local src = take and R.GetMediaItemTake_Source(take)
    if src then return { channels = R.GetMediaSourceNumChannels(src), source = "item" } end
  end
  local inp = input_of(tr)
  if inp.kind == "mono" then return { channels = 1, source = "input" } end
  if inp.kind == "stereo" then return { channels = 2, source = "input" } end
  return { channels = nil }
end

-- sidechain ---------------------------------------------------------------------------
-- Name matching is live: parameter names are read with TrackFX_GetParamName, never hard-coded by index.
local function find_param_like(tr, fx, words)
  for p = 0, R.TrackFX_GetNumParams(tr, fx) - 1 do
    local n = param_name(tr, fx, p):lower()
    for _, w in ipairs(words) do if n:find(w, 1, true) then return p end end
  end
  return nil
end

-- Every parameter of an effect as text ("0 Thresh = -20.0 dB | 1 Ratio = 4 | ..."), for bridge.log when a lookup fails.
local function dump_params(tr, fx)
  local out = {}
  for p = 0, R.TrackFX_GetNumParams(tr, fx) - 1 do
    local _, disp = R.TrackFX_GetFormattedParamValue(tr, fx, p, "")
    out[#out + 1] = p .. " " .. param_name(tr, fx, p) .. " = " .. tostring(disp)
  end
  return table.concat(out, " | ")
end

-- Find the parameter value whose display text contains `word`, by reading the display at many positions (never a guessed
-- index or value). Cockos plugins answer TrackFX_FormatParamValueNormalized; for others display_at sets, reads, restores.
-- Candidates by name first (detector / sidechain / aux / input / key), then every parameter. Returns p, norm, display.
local function find_param_value_containing(tr, fx, word)
  local n = R.TrackFX_GetNumParams(tr, fx)
  local function scan(p)
    for k = 0, 40 do
      local norm = k / 40
      local d = display_at(tr, fx, p, norm)
      if d and d:lower():find(word, 1, true) then return norm, d end
    end
  end
  local by_name, rest = {}, {}
  for p = 0, n - 1 do
    local nm = param_name(tr, fx, p):lower()
    if nm:find("detect", 1, true) or nm:find("side", 1, true) or nm:find("aux", 1, true) or nm:find("input", 1, true) or nm:find("key", 1, true) then
      by_name[#by_name + 1] = p
    else
      rest[#rest + 1] = p
    end
  end
  for _, group in ipairs({ by_name, rest }) do
    for _, p in ipairs(group) do
      local norm, d = scan(p)
      if norm then return p, norm, d end
    end
  end
  return nil
end

-- Third-party sidechain helpers. Pin masks: bit n of the mask is track channel n+1.
local SC = {}
-- Where each input pin should read from: main pins stay on track channels 1/2, key pins on channels 3/4.
-- 4 or more input pins = stereo main + stereo key. 2 input pins and ONE output pin = mono main + mono key (live 2026-12-17:
-- every Waves Mono dynamics plugin and FabFilter's mono version report in 2, out 1). 2 in and 2 out is a plain stereo plugin.
-- Anything else has no key input. Returns {{pin, mask}...} or nil.
function SC.layout(inpins, outpins)
  if inpins and inpins >= 4 then return { { 0, 1 }, { 1, 2 }, { 2, 4 }, { 3, 8 } } end
  if inpins == 2 and outpins == 1 then return { { 0, 1 }, { 1, 4 } } end
  return nil
end

function SC.read_maps(tr, fx, nin)
  local t = {}
  for p = 0, (nin or 0) - 1 do
    local lo, hi = R.TrackFX_GetPinMappings(tr, fx, 0, p)
    t[p] = { lo or 0, hi or 0 }
  end
  return t
end

-- Words that name the plugin's own external-key switch, best first. Names that only listen to or filter the key are skipped.
SC.SWITCH_WORDS = { "side chain input", "sidechain input", "side-chain input", "ext sc", "external side", "ext side", "ext key", "extkey", "external key", "external", "sidechain", "side chain",
                    "side-chain", "side_chain", "key input", "aux" }
SC.SWITCH_SKIP = { "expert", "level", "mode", "enabled", "auto", "listen", "audition", "monitor", "filter", "freq", "hpf", "lpf", "gain", "level", "solo", "hear", "mix", "q" }
SC.ON = { "ext", "side", "aux", "key", "on", "yes", "enabled", "sc" }
SC.OFF = { "off", "int", "no", "disabled" }

local function has_word(disp, list)
  local d = (disp or ""):lower()
  for _, w in ipairs(list) do
    if w == "on" or w == "no" or w == "sc" or w == "int" or w == "off" or w == "yes" then
      for tok in d:gmatch("%a+") do if tok == w then return true end end
    elseif d:find(w, 1, true) then return true end
  end
  return false
end

-- Find the parameter that turns the key input on, by name, then by what its values read. Sets it and reads it back.
-- Returns {param, display, index} or nil. The name list and every display tried are in `tried` for bridge.log.
function SC.enable_switch(tr, fx)
  local seen, tried = {}, {}
  local cands = {}
  for _, w in ipairs(SC.SWITCH_WORDS) do
    for p = 0, R.TrackFX_GetNumParams(tr, fx) - 1 do
      if not seen[p] then
        local nm = param_name(tr, fx, p):lower()
        local skip = false
        for _, sk in ipairs(SC.SWITCH_SKIP) do
          if sk == "q" then
            if nm == "q" then skip = true end
          elseif nm:find(sk, 1, true) then skip = true end
        end
        if not skip and nm:find(w, 1, true) then seen[p] = true; cands[#cands + 1] = p end
      end
    end
  end
  -- "SC" as a whole word, last
  for p = 0, R.TrackFX_GetNumParams(tr, fx) - 1 do
    if not seen[p] then
      for tok in param_name(tr, fx, p):lower():gmatch("%a+") do
        if tok == "sc" and not param_name(tr, fx, p):lower():find("listen", 1, true) then seen[p] = true; cands[#cands + 1] = p; break end
      end
    end
  end
  for _, p in ipairs(cands) do
    for k = 10, 0, -1 do                                -- 1.0 first: a two-state switch is cleanest at its end
      local norm = k / 10
      local d = display_at(tr, fx, p, norm)
      tried[#tried + 1] = param_name(tr, fx, p) .. "@" .. norm .. "=" .. tostring(d)
      if has_word(d, SC.ON) and not has_word(d, SC.OFF) then
        local before = R.TrackFX_GetParamNormalized(tr, fx, p)
        R.TrackFX_SetParamNormalized(tr, fx, p, norm)
        local _, shown = R.TrackFX_GetFormattedParamValue(tr, fx, p, "")
        if has_word(shown, SC.ON) and not has_word(shown, SC.OFF) then
          -- the same switch once per band ("Band 1 SC" ... "Band 6 SC", Waves C6): turn every sibling on too
          local key = param_name(tr, fx, p):lower():gsub("%d+", "#")
          local count = 1
          for q = 0, R.TrackFX_GetNumParams(tr, fx) - 1 do
            if q ~= p and (param_name(tr, fx, q):lower():gsub("%d+", "#")) == key and key:find("#", 1, true) then
              R.TrackFX_SetParamNormalized(tr, fx, q, norm)
              local _, sh = R.TrackFX_GetFormattedParamValue(tr, fx, q, "")
              if has_word(sh, SC.ON) and not has_word(sh, SC.OFF) then count = count + 1 end
            end
          end
          return { param = param_name(tr, fx, p), index = p, display = shown, before = before, count = count }
        end
        R.TrackFX_SetParamNormalized(tr, fx, p, before)
      end
    end
  end
  return nil, tried
end

local SC_AMOUNT = {                        -- threshold dB, ratio, attack ms, release ms
  light = { thresh = -18, ratio = 2, attack = 10, release = 200 },
  medium = { thresh = -24, ratio = 4, attack = 3, release = 120 },
  heavy = { thresh = -30, ratio = 8, attack = 1, release = 80 },
}

-- Order matters: everything that can refuse is checked before the first change to the target's channels or the sends,
-- and anything this call did create is taken back if a later step refuses. A refusal leaves the project as it was.
function ops.setup_sidechain(a)
  local amt = SC_AMOUNT[a.amount or "medium"]
  if not amt then return err("bad_args", "amount must be light, medium or heavy") end
  local trig, c, m = one_track(a.trigger)
  if not trig then return err(c, m) end
  local tgt, c2, m2 = one_track(a.target)
  if not tgt then return err(c2, m2) end
  if trig == tgt then return err("bad_args", "the trigger and the target are the same track") end
  local fx, added = a.fx_index, false
  if fx == nil and type(a.fx) == "string" then            -- add the compressor inside this undo block
    local tries = { a.fx }
    local prefix = a.fx:match("^(%w+):%s")
    if prefix and FX_PREFIX[prefix:upper()] then
      tries[#tries + 1] = prefix .. ": " .. clean_fx_name(a.fx)
      tries[#tries + 1] = clean_fx_name(a.fx)
    end
    fx = -1
    local wbefore = fxw_before(tgt)
    for _, name in ipairs(tries) do
      fx = R.TrackFX_AddByName(tgt, name, false, -1)
      if fx >= 0 then break end
    end
    if fx < 0 then return err("not_found", "fx not found: " .. a.fx) end
    fxw_after(tgt, wbefore, fxw_mode(a, "never"))     -- touches two tracks: a batch
    added = true
  end
  if type(fx) ~= "number" or fx < 0 or fx >= R.TrackFX_GetCount(tgt) then
    return err("not_found", "compressor not found on target")
  end
  local _, raw = R.TrackFX_GetFXName(tgt, fx, "")
  local is_reacomp = clean_fx_name(raw) == "ReaComp"
  local old_nchan = math.floor(R.GetMediaTrackInfo_Value(tgt, "I_NCHAN"))
  local made_send, old_dst
  local layout, old_maps, nin
  local function rollback(why)
    if made_send then R.RemoveTrackSend(trig, 0, made_send) end
    if made_send == nil and old_dst ~= nil then
      local i = find_send(trig, R.GetTrackGUID(tgt))
      if i then R.SetTrackSendInfo_Value(trig, 0, i, "I_DSTCHAN", old_dst) end
    end
    if R.GetMediaTrackInfo_Value(tgt, "I_NCHAN") ~= old_nchan then R.SetMediaTrackInfo_Value(tgt, "I_NCHAN", old_nchan) end
    if old_maps and not added then
      for p, m in pairs(old_maps) do R.TrackFX_SetPinMappings(tgt, fx, 0, p, m[1], m[2]) end
    end
    if added then R.TrackFX_Delete(tgt, fx) end
    return err("refused", why)
  end
  -- 1. find how this compressor takes a key signal (nothing has been changed yet except a compressor this call added)
  local detector                                        -- {p, norm} for ReaComp
  local pins_ok = false
  if is_reacomp then
    local p, norm, d = find_param_value_containing(tgt, fx, "aux")
    if not p then
      -- REAPER 7.58: ReaComp has no named detector menu. "SignIn" is the detector's first input channel as a number
      -- (0..1084; seen live 2026-12-17): 0 = channels 1/2 (main), 2 = channels 3/4 (the aux pair the send feeds).
      for q = 0, R.TrackFX_GetNumParams(tgt, fx) - 1 do
        if param_name(tgt, fx, q):lower() == "signin" then
          local rng = display_range(tgt, fx, q)
          if rng.numeric and rng.hi >= 2 then p, d = q, "channels 3/4 (SignIn = 2)" end
        end
      end
      if p then detector = { p = p, value = 2, disp = d } end
    end
    if not p then
      log("setup_sidechain: no ReaComp parameter has a display containing 'aux'. ReaComp parameters on this REAPER: " .. dump_params(tgt, fx))
      return rollback("could not find ReaComp's auxiliary detector input. Its parameter list is in bridge.log, send me those lines.")
    end
    detector = detector or { p = p, norm = norm, disp = d }
  else
    local _, inpins, outpins = R.TrackFX_GetIOSize(tgt, fx)
    layout = SC.layout(inpins, outpins)
    if not layout then
      log("setup_sidechain: " .. clean_fx_name(raw) .. " has " .. tostring(inpins) .. " input and " .. tostring(outpins) .. " output pins, no key input. Parameters: " .. dump_params(tgt, fx))
      return rollback(clean_fx_name(raw) .. " has no sidechain input (it has " .. tostring(inpins) ..
                      " input and " .. tostring(outpins) .. " output pins). Use ReaComp, or a version of the plugin with a key input (for example Waves C6-SideChain).")
    end
    old_maps = SC.read_maps(tgt, fx, inpins)
    nin = inpins
  end
  local idx, set, missing, note
  local function write_steps()
    -- 2. the target needs channels 3/4 for the key signal
    if old_nchan < 4 then R.SetMediaTrackInfo_Value(tgt, "I_NCHAN", 4) end
    -- 3. send trigger -> target channels 3/4. The trigger keeps its own master send. Reuse an existing send.
    idx = find_send(trig, R.GetTrackGUID(tgt))
    if not idx then
      idx = R.CreateTrackSend(trig, tgt)
      if idx < 0 then return rollback("REAPER would not create the send") end
      made_send = idx
    else
      old_dst = math.floor(R.GetTrackSendInfo_Value(trig, 0, idx, "I_DSTCHAN"))
    end
    R.SetTrackSendInfo_Value(trig, 0, idx, "I_DSTCHAN", 2)
    -- 4. make the compressor listen to channels 3/4
    set, missing, note = {}, {}, nil
    if detector and detector.value then
      local r = set_param_value(tgt, fx, detector.p, detector.value)
      if not r then return rollback("could not set " .. param_name(tgt, fx, detector.p) .. " to " .. detector.value) end
      set.detector_input = detector.disp .. ", reads " .. tostring(r.display)
      set.detector_param = param_name(tgt, fx, detector.p)
    elseif detector then
      R.TrackFX_SetParamNormalized(tgt, fx, detector.p, detector.norm)
      set.detector_input = select(2, R.TrackFX_GetFormattedParamValue(tgt, fx, detector.p, ""))
      set.detector_param = param_name(tgt, fx, detector.p)
    else
      for _, pm in ipairs(layout) do
        if not R.TrackFX_SetPinMappings(tgt, fx, 0, pm[1], pm[2], 0) then
          log("setup_sidechain: pin mapping refused. Parameters: " .. dump_params(tgt, fx))
          return rollback(clean_fx_name(raw) .. " does not accept pin mappings")
        end
      end
      local read = {}
      for _, pm in ipairs(layout) do
        local lo = R.TrackFX_GetPinMappings(tgt, fx, 0, pm[1])
        read[#read + 1] = { pin = pm[1], mask = lo }
        if lo ~= pm[2] then
          log("setup_sidechain: pin " .. pm[1] .. " reads back mask " .. tostring(lo) .. ", wanted " .. pm[2])
          return rollback(clean_fx_name(raw) .. ": REAPER did not keep the pin mapping (pin " .. (pm[1] + 1) .. ")")
        end
      end
      set.pins = read
      local sw, tried = SC.enable_switch(tgt, fx)
      if sw then
        set.switch = sw.param .. " = " .. sw.display .. (sw.count > 1 and (" (and " .. (sw.count - 1) .. " like it)") or "")
        set.switch_index = sw.index
      else
        log("setup_sidechain: no external-sidechain switch found by name. Tried: " .. table.concat(tried or {}, " | ") ..
            ". Parameters: " .. dump_params(tgt, fx))
        note = "key signal is wired to the plugin's pins 3/4, but I found no switch for it by name. Turn on the plugin's own external sidechain option (the parameter list is in bridge.log)."
      end
    end
    -- 5. amount: threshold, ratio, attack, release, found by name
    local wanted = { { "thresh", "thresh", amt.thresh }, { "ratio", "ratio", amt.ratio },
                     { "attack", "attack", amt.attack }, { "release", "release", amt.release } }
    for _, w in ipairs(wanted) do
      local p = find_param_like(tgt, fx, { w[2] })
      local r = p and set_param_value(tgt, fx, p, w[3])
      if r then set[w[1]] = r.display else missing[#missing + 1] = w[1] end
    end
    if #missing > 0 then log("setup_sidechain: could not set " .. table.concat(missing, ", ") .. ". Parameters: " .. dump_params(tgt, fx)) end

  end
  local ok, res, rc, rm = pcall(write_steps)
  if not ok then
    log("setup_sidechain: error after the first change, rolling back: " .. tostring(res))
    return rollback("error while setting up the sidechain: " .. tostring(res):match("^[^\n]*"))
  end
  if res == nil and rc then return nil, rc, rm end         -- a refusal from inside (already rolled back)
  return { send_index = idx, fx_index = fx, fx = clean_fx_name(raw), set = set, missing = missing, note = note,
           nchan = math.floor(R.GetMediaTrackInfo_Value(tgt, "I_NCHAN")) }
end

------------------------------------------------------------------------------------------
-- batch 2 part 1: volume under automation, FX bus, make mono, presets, render
-- (helpers live in the B2 table: the main chunk is close to Lua's limit of 200 locals)
------------------------------------------------------------------------------------------
local B2 = {}
B2.ENV_MAX_DB = 12

-- The track's Volume envelope when it exists and is active, else nil.
function B2.vol_envelope(tr)
  local env = R.GetTrackEnvelopeByName(tr, "Volume")
  if not env then return nil end
  local ok, act = R.GetSetEnvelopeInfo_String(env, "ACTIVE", "", false)
  if ok and act == "1" then return env end
  return nil
end

function B2.env_points(env)
  local n = R.CountEnvelopePointsEx(env, -1)
  local items = R.CountAutomationItems(env)
  for ai = 0, items - 1 do n = n + R.CountEnvelopePointsEx(env, ai) end
  return n, items
end

-- Multiply every point (the envelope itself and each automation item) by `db`, in the envelope's own scaling.
function B2.shift_envelope(env, db)
  local mode = R.GetEnvelopeScalingMode(env)
  local mul, max_amp = 10 ^ (db / 20), 10 ^ (B2.ENV_MAX_DB / 20)
  local moved, clamped = 0, 0
  local function pass(ai)
    for i = 0, R.CountEnvelopePointsEx(env, ai) - 1 do
      local ok, t, v, shape, tension, sel = R.GetEnvelopePointEx(env, ai, i)
      if ok then
        local amp = R.ScaleFromEnvelopeMode(mode, v) * mul
        if amp > max_amp then amp = max_amp; clamped = clamped + 1 end
        R.SetEnvelopePointEx(env, ai, i, t, R.ScaleToEnvelopeMode(mode, amp), shape, tension, sel, true)
        moved = moved + 1
      end
    end
    R.Envelope_SortPointsEx(env, ai)
  end
  pass(-1)
  for ai = 0, R.CountAutomationItems(env) - 1 do pass(ai) end
  return moved, clamped
end

-- fader_modes: set of I_AUTOMODE values where D_VOL is used even though an envelope is active (probe P1 result).
function B2.fader_set(list)
  local s = {}
  for _, m in ipairs(list or {}) do s[m] = true end
  return s
end

-- Refuse (nil, code, message) before anything is written when the envelope is being recorded.
function B2.check_volume(tr, fader_modes)
  local env = B2.vol_envelope(tr)
  if not env then return true end
  local am = math.floor(R.GetMediaTrackInfo_Value(tr, "I_AUTOMODE"))
  if am >= 2 and not fader_modes[am] then
    return nil, "refused", track_name_of(tr) .. " is in write, touch or latch automation. Switch it to read first."
  end
  return true
end

function B2.shift_track_volume(tr, db, fader_modes)
  local env = B2.vol_envelope(tr)
  local am = math.floor(R.GetMediaTrackInfo_Value(tr, "I_AUTOMODE"))
  if env and not fader_modes[am] then
    local moved, clamped = B2.shift_envelope(env, db)
    return { track = track_name_of(tr), via = "envelope", points = moved, clamped = clamped }
  end
  local cur = amp_to_db(R.GetMediaTrackInfo_Value(tr, "D_VOL"))
  local new = math.max(-150, math.min(12, cur + db))
  R.SetMediaTrackInfo_Value(tr, "D_VOL", db_to_amp(new))
  return { track = track_name_of(tr), via = "fader", vol_db = round(new, 3) }
end

-- READ: what a volume move or a mono fix needs to know about each track
function ops.track_volume_mode(a)
  local trs, c, m = resolve_tracks(a.guids or {})
  if not trs then return err(c, m) end
  local out = {}
  for i, tr in ipairs(trs) do
    local env = B2.vol_envelope(tr)
    local pts, items = 0, 0
    if env then pts, items = B2.env_points(env) end
    out[i] = {
      guid = a.guids[i], name = track_name_of(tr),
      vol_db = round(amp_to_db(R.GetMediaTrackInfo_Value(tr, "D_VOL")), 3),
      env_active = env ~= nil, points = pts, autoitems = items,
      automode = math.floor(R.GetMediaTrackInfo_Value(tr, "I_AUTOMODE")),
      panmode = math.floor(R.GetMediaTrackInfo_Value(tr, "I_PANMODE")),
      panlaw = round(R.GetMediaTrackInfo_Value(tr, "D_PANLAW"), 4),
      pan = round(R.GetMediaTrackInfo_Value(tr, "D_PAN"), 4),
      width = round(R.GetMediaTrackInfo_Value(tr, "D_WIDTH"), 4),
      items = R.CountTrackMediaItems(tr),
    }
  end
  local ok, law = R.get_config_var_string("panlaw")
  return { tracks = out, project_panlaw = ok and tonumber(law) or nil }
end

-- WRITE: shift volume by dB on tracks, moving automation points on automated tracks. One undo block (the handler's).
function ops.shift_volume(a)
  if type(a.tracks) ~= "table" or #a.tracks == 0 then return err("bad_args", "shift_volume: tracks must be a list") end
  local guids = {}
  for _, e in ipairs(a.tracks) do
    if type(e.db) ~= "number" then return err("bad_args", "shift_volume: db must be a number") end
    guids[#guids + 1] = e.guid
  end
  local trs, c, m = resolve_tracks(guids)
  if not trs then return err(c, m) end
  local fm = B2.fader_set(a.fader_modes)
  for _, tr in ipairs(trs) do
    local ok, c2, m2 = B2.check_volume(tr, fm)
    if not ok then return err(c2, m2) end
  end
  local out, pts = {}, 0
  for i, tr in ipairs(trs) do
    local r = B2.shift_track_volume(tr, a.tracks[i].db, fm)
    pts = pts + (r.points or 0)
    out[#out + 1] = r
  end
  return { tracks = out, points = pts }
end

-- Probe P1/P2: what D_VOL does on a track with an active Volume envelope. Makes a scratch track, deletes it again.
function ops.probe_fader(_)
  local idx = R.CountTracks(0)
  R.InsertTrackAtIndex(idx, false)
  local tr = R.GetTrack(0, idx)
  local sel = {}
  for i = 0, R.CountTracks(0) - 1 do
    local t = R.GetTrack(0, i)
    if R.GetMediaTrackInfo_Value(t, "I_SELECTED") > 0 then sel[#sel + 1] = t end
  end
  local out = { notes = {} }
  local ok, why = pcall(function()
    local env = R.GetTrackEnvelopeByName(tr, "Volume")
    if not env then
      local id = find_action("vol_env_toggle")
      if id then
        R.SetOnlyTrackSelected(tr)
        R.Main_OnCommand(id, 0)
        env = R.GetTrackEnvelopeByName(tr, "Volume")
      end
    end
    if not env then out.notes[#out.notes + 1] = "no Volume envelope could be created on the scratch track"; return end
    R.GetSetEnvelopeInfo_String(env, "ACTIVE", "1", true)
    local mode = R.GetEnvelopeScalingMode(env)
    out.scaling_mode = mode
    local a1 = R.ScaleFromEnvelopeMode(mode, R.ScaleToEnvelopeMode(mode, 0.5))
    out.scaling_roundtrip = round(a1, 4)                   -- P2: 0.5 in, expect 0.5 out
    local half = R.ScaleToEnvelopeMode(mode, 0.5)
    for i = 0, 2 do R.InsertEnvelopePointEx(env, -1, i, half, 0, 0, false, true) end
    R.Envelope_SortPointsEx(env, -1)
    out.modes = {}
    for _, am in ipairs({ 0, 1 }) do
      R.SetMediaTrackInfo_Value(tr, "I_AUTOMODE", am)
      R.SetMediaTrackInfo_Value(tr, "D_VOL", 1.0)
      local _, v0 = R.GetTrackUIVolPan(tr)
      local _, e0 = R.Envelope_Evaluate(env, 1.0, 44100, 0)
      R.SetMediaTrackInfo_Value(tr, "D_VOL", 0.5)
      local _, v1 = R.GetTrackUIVolPan(tr)
      local _, e1 = R.Envelope_Evaluate(env, 1.0, 44100, 0)
      out.modes[#out.modes + 1] = { automode = am, ui_before = v0, ui_after = v1, env_before = e0, env_after = e1,
                                    fader_is_offset = (v0 and v1 and v0 > 0) and math.abs(v1 / v0 - 0.5) < 0.05 or false }
    end
    R.SetMediaTrackInfo_Value(tr, "D_VOL", 1.0)
  end)
  if not ok then out.notes[#out.notes + 1] = "probe error: " .. tostring(why) end
  R.DeleteTrack(tr)
  for i = 0, R.CountTracks(0) - 1 do R.SetTrackSelected(R.GetTrack(0, i), false) end
  for _, t in ipairs(sel) do R.SetTrackSelected(t, true) end
  return out
end

-- stereo_fix ------------------------------------------------------------------------------
-- tracks: [{guid, chanmode?, width?, panmode?, pan?, panlaw?, gain_db?}]  chanmode: 2 downmix, 3 left, 4 right
function ops.stereo_fix(a)
  if type(a.tracks) ~= "table" or #a.tracks == 0 then return err("bad_args", "stereo_fix: tracks must be a list") end
  local guids = {}
  for _, e in ipairs(a.tracks) do guids[#guids + 1] = e.guid end
  local trs, c, m = resolve_tracks(guids)
  if not trs then return err(c, m) end
  local fm = B2.fader_set(a.fader_modes)
  for i, tr in ipairs(trs) do
    local e = a.tracks[i]
    if e.gain_db ~= nil then
      if type(e.gain_db) ~= "number" then return err("bad_args", "stereo_fix: gain_db must be a number") end
      local ok, c2, m2 = B2.check_volume(tr, fm)
      if not ok then return err(c2, m2) end
    end
    if e.chanmode ~= nil and not (e.chanmode == 0 or (e.chanmode >= 1 and e.chanmode <= 4)) then
      return err("bad_args", "stereo_fix: chanmode must be 0 to 4")
    end
  end
  local out = {}
  for i, tr in ipairs(trs) do
    local e, r = a.tracks[i], { track = track_name_of(tr) }
    if e.chanmode ~= nil then
      local n = 0
      for k = 0, R.CountTrackMediaItems(tr) - 1 do
        local take = R.GetActiveTake(R.GetTrackMediaItem(tr, k))
        if take then R.SetMediaItemTakeInfo_Value(take, "I_CHANMODE", e.chanmode); n = n + 1 end
      end
      r.items = n
    end
    if e.panmode ~= nil then R.SetMediaTrackInfo_Value(tr, "I_PANMODE", e.panmode) end
    if e.panlaw ~= nil then R.SetMediaTrackInfo_Value(tr, "D_PANLAW", e.panlaw) end
    if e.width ~= nil then R.SetMediaTrackInfo_Value(tr, "D_WIDTH", math.max(-1, math.min(1, e.width))) end
    if e.pan ~= nil then R.SetMediaTrackInfo_Value(tr, "D_PAN", math.max(-1, math.min(1, e.pan))) end
    if e.gain_db ~= nil then
      local g = B2.shift_track_volume(tr, e.gain_db, fm)
      r.via, r.points, r.vol_db = g.via, g.points, g.vol_db
    end
    if e.name ~= nil then R.GetSetMediaTrackInfo_String(tr, "P_NAME", e.name, true) end
    r.width = round(R.GetMediaTrackInfo_Value(tr, "D_WIDTH"), 3)
    r.pan = round(R.GetMediaTrackInfo_Value(tr, "D_PAN"), 3)
    out[#out + 1] = r
  end
  return { tracks = out }
end

-- make_bus ----------------------------------------------------------------------------------
-- a: sources [guid], name, bus (guid of an existing bus to reuse), after (guid), plugin (raw FX string), kind,
--    send_db, pre_fader, color {r,g,b}
function ops.make_bus(a)
  if type(a.sources) ~= "table" or #a.sources == 0 then return err("bad_args", "make_bus: sources must be a list") end
  if type(a.name) ~= "string" or a.name == "" then return err("bad_args", "make_bus: name is required") end
  local srcs, c, m = resolve_tracks(a.sources)
  if not srcs then return err(c, m) end
  local bus, created = nil, false
  if a.bus then
    bus, c, m = one_track(a.bus)
    if not bus then return err(c, m) end
  else
    local at = R.CountTracks(0)
    if a.after then
      local t, c2, m2 = one_track(a.after)
      if not t then return err(c2, m2) end
      at = math.floor(R.GetMediaTrackInfo_Value(t, "IP_TRACKNUMBER"))      -- 1-based number = index of the next slot
    end
    R.InsertTrackAtIndex(at, true)
    bus = R.GetTrack(0, at)
    R.GetSetMediaTrackInfo_String(bus, "P_NAME", a.name, true)
    local col = color_arg(a.color)
    if col then R.SetMediaTrackInfo_Value(bus, "I_CUSTOMCOLOR", col) end
    created = true
  end
  local bus_guid = R.GetTrackGUID(bus)
  local fx, notes = nil, {}
  if created and a.plugin then
    local r, c3, m3 = ops.add_fx({ guid = bus_guid, fx = a.plugin, fx_window = fxw_mode(a, #(a.sources or {}) > 1 and "never" or "reaper") })
    if not r then return err(c3, m3) end
    if r.offline then return err("refused", a.plugin .. " is offline and did not load") end
    fx = r
    local idx = r.fx_index
    local wet = R.TrackFX_GetParamFromIdent(bus, idx, ":wet")
    if wet >= 0 and a.kind ~= "parallel_comp" then R.TrackFX_SetParamNormalized(bus, idx, wet, 1.0)
    elseif a.kind ~= "parallel_comp" then notes[#notes + 1] = "no wet control found" end
    if a.kind == "reverb" or a.kind == "delay" then               -- only the effect should leave the bus
      local dry = find_param_like(bus, idx, { "dry" })
      if dry then R.TrackFX_SetParamNormalized(bus, idx, dry, 0.0) else notes[#notes + 1] = "no dry control found" end
    end
    if a.kind == "parallel_comp" then
      local p = find_param_like(bus, idx, { "ratio" })
      local rng = p and display_range(bus, idx, p)
      if p and rng.numeric then
        local n = norm_for_display(bus, idx, p, 4, rng)
        if n then R.TrackFX_SetParamNormalized(bus, idx, p, n) end
      else notes[#notes + 1] = "ratio not set" end
      local q = find_param_like(bus, idx, { "attack" })
      local rng2 = q and display_range(bus, idx, q)
      if q and rng2.numeric then
        local n = norm_for_display(bus, idx, q, 3, rng2)
        if n then R.TrackFX_SetParamNormalized(bus, idx, q, n) end
      else notes[#notes + 1] = "attack not set" end
    end
  end
  local sends = {}
  for _, src in ipairs(srcs) do
    if src ~= bus then
      local sidx, made = find_send(src, bus_guid), false
      if not sidx then
        sidx = R.CreateTrackSend(src, bus)
        if sidx < 0 then return err("refused", "REAPER would not create the send") end
        made = true
      end
      if a.send_db ~= nil then R.SetTrackSendInfo_Value(src, 0, sidx, "D_VOL", db_to_amp(a.send_db)) end
      R.SetTrackSendInfo_Value(src, 0, sidx, "I_SENDMODE", a.pre_fader and SEND_MODE.post_fx or SEND_MODE.post)
      sends[#sends + 1] = { track = track_name_of(src), created = made,
                            db = round(amp_to_db(R.GetTrackSendInfo_Value(src, 0, sidx, "D_VOL")), 2) }
    end
  end
  return { bus = bus_guid, name = track_name_of(bus), created = created, fx = fx, sends = sends, notes = notes }
end

-- presets -------------------------------------------------------------------------------------
function B2.fx_of(a)
  local tr, c, m = one_track(a.guid)
  if not tr then return nil, c, m end
  if type(a.fx_index) ~= "number" or a.fx_index < 0 or a.fx_index >= R.TrackFX_GetCount(tr) then
    return nil, "not_found", "fx not found"
  end
  return tr
end

function B2.preset_state(tr, fx)
  local idx, n = R.TrackFX_GetPresetIndex(tr, fx)
  local _, name = R.TrackFX_GetPreset(tr, fx, "")
  local _, fxname = R.TrackFX_GetFXName(tr, fx, "")
  return { index = idx, count = n, name = name or "", fx = clean_fx_name(fxname or "") }
end

function B2.all_params(tr, fx)
  local out = {}
  for p = 0, R.TrackFX_GetNumParams(tr, fx) - 1 do out[#out + 1] = R.TrackFX_GetParamNormalized(tr, fx, p) end
  return out
end

function B2.put_params(tr, fx, vals)
  for p, v in ipairs(vals) do R.TrackFX_SetParamNormalized(tr, fx, p - 1, v) end
end

function ops.preset_info(a)
  local tr, c, m = B2.fx_of(a)
  if not tr then return err(c, m) end
  return B2.preset_state(tr, a.fx_index)
end

-- Lists every preset name by stepping through them, then puts the plugin back as it was. Writes a heartbeat so the
-- client does not think REAPER is gone during a long scan.
function ops.preset_scan(a)
  local tr, c, m = B2.fx_of(a)
  if not tr then return err(c, m) end
  local fx = a.fx_index
  local before = B2.preset_state(tr, fx)
  local params = B2.all_params(tr, fx)
  local names = {}
  for i = 0, before.count - 1 do
    R.TrackFX_SetPresetByIndex(tr, fx, i)
    local _, nm = R.TrackFX_GetPreset(tr, fx, "")
    names[#names + 1] = nm or ""
    if i % 25 == 24 then write_heartbeat() end
  end
  if before.index >= 0 then R.TrackFX_SetPresetByIndex(tr, fx, before.index) end
  B2.put_params(tr, fx, params)
  return { names = names, count = before.count, fx = before.fx, index = before.index }
end

-- action: next | previous | index (value = 0-based) | name (value = text)
function ops.preset_step(a)
  local tr, c, m = B2.fx_of(a)
  if not tr then return err(c, m) end
  local fx, st = a.fx_index, B2.preset_state(tr, a.fx_index)
  if st.count == 0 then return err("not_found", "this plugin has no presets") end
  if a.action == "next" or a.action == "previous" then
    local d = a.action == "next" and 1 or -1
    if st.index < 0 then R.TrackFX_NavigatePresets(tr, fx, d)
    else R.TrackFX_SetPresetByIndex(tr, fx, (st.index + d) % st.count) end
  elseif a.action == "index" then
    if type(a.value) ~= "number" or a.value < 0 or a.value >= st.count then return err("bad_args", "preset number out of range") end
    R.TrackFX_SetPresetByIndex(tr, fx, math.floor(a.value))
  elseif a.action == "name" then
    if not R.TrackFX_SetPreset(tr, fx, tostring(a.value)) then return err("not_found", "no preset called " .. tostring(a.value)) end
  else
    return err("bad_args", "preset_step: action must be next, previous, index or name")
  end
  set_touched({ guid = a.guid, fx_index = fx })
  return B2.preset_state(tr, fx)
end

function ops.fx_snapshot(a)
  local tr, c, m = B2.fx_of(a)
  if not tr then return err(c, m) end
  local st = B2.preset_state(tr, a.fx_index)
  st.params = B2.all_params(tr, a.fx_index)
  return st
end

function ops.fx_restore(a)
  local tr, c, m = B2.fx_of(a)
  if not tr then return err(c, m) end
  if type(a.params) ~= "table" then return err("bad_args", "fx_restore: params must be a list") end
  if a.preset_index ~= nil and a.preset_index >= 0 then R.TrackFX_SetPresetByIndex(tr, a.fx_index, a.preset_index) end
  B2.put_params(tr, a.fx_index, a.params)
  return { restored = #a.params }
end

-- batch 3 part A: views. A window opens only when the owner asks for one (batch adds never call these).
-- TrackFX_Show flags (ReaScript API): 0 hide chain, 1 show chain, 2 hide floating window, 3 show floating window.
function ops.fx_show(a)
  local trs, c, m = resolve_tracks({ a.guid })
  if not trs then return err(c, m) end
  local tr = trs[1]
  if a.fx_index < 0 or a.fx_index >= R.TrackFX_GetCount(tr) then return err("not_found", "fx not found") end
  local want = a.state ~= "hide"
  if a.chain then
    R.TrackFX_Show(tr, a.fx_index, want and 1 or 0)
    return { open = want, chain = true }
  end
  local was = R.TrackFX_GetFloatingWindow(tr, a.fx_index) ~= nil
  if want ~= was then R.TrackFX_Show(tr, a.fx_index, want and 3 or 2) end
  return { open = want, was = was, changed = want ~= was }
end

-- what = "mixer" (state show|hide|toggle: reads the toggle first, so "show" twice is not a hide)
--        "fx_windows" (closes every floating FX window of the given tracks, or of all tracks and the master)
function ops.ui_view(a)
  if a.what == "mixer" then
    local id, c, m = need_action("mixer_toggle")
    if not id then return err(c, m) end
    local st = R.GetToggleCommandState(id)
    if st < 0 then return err("refused", "could not read whether the mixer is open") end
    local vis = st == 1
    local target = vis
    if a.state == "show" then target = true elseif a.state == "hide" then target = false else target = not vis end
    if target ~= vis then R.Main_OnCommand(id, 0) end
    return { visible = target, was = vis, changed = target ~= vis }
  elseif a.what == "fx_windows" then
    local trs = {}
    if type(a.guids) == "table" and #a.guids > 0 then
      local t, c, m = resolve_tracks(a.guids)
      if not t then return err(c, m) end
      trs = t
    else
      for i = 0, R.CountTracks(0) - 1 do trs[#trs + 1] = R.GetTrack(0, i) end
      if R.GetMasterTrack then trs[#trs + 1] = R.GetMasterTrack(0) end
    end
    local closed = 0
    for _, tr in ipairs(trs) do
      for i = 0, R.TrackFX_GetCount(tr) - 1 do
        if R.TrackFX_GetFloatingWindow(tr, i) then R.TrackFX_Show(tr, i, 2); closed = closed + 1 end
      end
    end
    return { closed = closed, tracks = #trs }
  end
  return err("bad_args", "ui_view: what must be mixer or fx_windows")
end

-- render ----------------------------------------------------------------------------------------
B2.RENDER_NUMS = { "RENDER_SETTINGS", "RENDER_BOUNDSFLAG", "RENDER_STARTPOS", "RENDER_ENDPOS", "RENDER_CHANNELS",
                   "RENDER_SRATE", "RENDER_DITHER", "RENDER_TAILFLAG", "RENDER_TAILMS", "RENDER_ADDTOPROJ",
                   "RENDER_NORMALIZE", "RENDER_NORMALIZE_TARGET", "RENDER_BRICKWALL" }
B2.RENDER_STRS = { "RENDER_FILE", "RENDER_PATTERN", "RENDER_FORMAT" }

function ops.render_get(_)
  local settings, strings = {}, {}
  for _, k in ipairs(B2.RENDER_NUMS) do settings[k] = R.GetSetProjectInfo(0, k, 0, false) end
  for _, k in ipairs(B2.RENDER_STRS) do
    local ok, s = R.GetSetProjectInfo_String(0, k, "", false)
    strings[k] = ok and s or ""
  end
  local targets = {}
  local ok, t = R.GetSetProjectInfo_String(0, "RENDER_TARGETS", "", false)
  if ok and t and t ~= "" then
    for p in t:gmatch("[^;]+") do targets[#targets + 1] = p end
  end
  local _, _, nreg = R.CountProjectMarkers(0)
  local ts, te = R.GetSet_LoopTimeRange2(0, false, false, 0, 0, false)
  return { settings = settings, strings = strings, targets = targets, regions = nreg or 0,
           time_selection = (te and te > ts) and { start = ts, ["end"] = te } or nil }
end

function ops.render_set(a)
  local n = 0
  for k, v in pairs(a.settings or {}) do
    if type(v) ~= "number" then return err("bad_args", "render_set: " .. tostring(k) .. " must be a number") end
    R.GetSetProjectInfo(0, k, v, true); n = n + 1
  end
  for k, v in pairs(a.strings or {}) do
    R.GetSetProjectInfo_String(0, k, tostring(v), true); n = n + 1
  end
  return { set = n }
end

-- Runs the render through the "auto-close" action only. The dialog variant is modal and would freeze this script.
function ops.render_run(_)
  local id, c, m = need_action("render_last")
  if not id then return err(c, m) end
  R.Main_OnCommand(id, 0)
  -- No RENDER_STATS / RENDER_STATS_SUMMARY read: with REAPER's "save render statistics" preference off, that read
  -- opens a modal "enable this preference?" dialog and freezes this script (seen live 2026-12-17). Python measures instead.
  local ok, summary, ok2, stats = true, "", true, ""
  return { action = id, summary = ok and summary or "", stats = ok2 and stats or "" }
end

-- Probe P3: action names that contain a word (render, dry run ...). Main section only.
function ops.list_actions(a)
  if not action_index then load_action_index() end
  local q, out = tostring(a.query or ""):lower(), {}
  for name, id in pairs(action_index) do
    if q == "" or name:find(q, 1, true) then out[#out + 1] = { id = id, name = name } end
  end
  table.sort(out, function(x, y) return x.name < y.name end)
  local limit = math.min(tonumber(a.limit) or 60, 200)
  while #out > limit do out[#out] = nil end
  return { actions = out }
end

------------------------------------------------------------------------------------------
-- batch 3 part B: remove plugin, delete tracks, inputs, record modes, takes, regions, tempo, automation.
-- Python asks for every confirm before it calls any of these; the ops themselves only validate and do.
------------------------------------------------------------------------------------------
function ops.remove_fx(a)
  local list = {}
  for _, it in ipairs(a.items or {}) do
    local trs, c, m = resolve_tracks({ it.guid })
    if not trs then return err(c, m) end
    if it.fx_index < 0 or it.fx_index >= R.TrackFX_GetCount(trs[1]) then return err("not_found", "fx not found") end
    list[#list + 1] = { tr = trs[1], guid = it.guid, i = it.fx_index }
  end
  table.sort(list, function(x, y) if x.guid ~= y.guid then return x.guid < y.guid end return x.i > y.i end)   -- highest index first
  local n = 0
  for _, e in ipairs(list) do if R.TrackFX_Delete(e.tr, e.i) then n = n + 1 end end
  return { removed = n }
end

-- Deleting a track that closes a folder moves the close to the track before it, so the folder does not swallow later tracks.
function ops.delete_tracks(a)
  local trs, c, m = resolve_tracks(a.guids)
  if not trs then return err(c, m) end
  local list = {}
  for _, tr in ipairs(trs) do list[#list + 1] = { tr = tr, n = math.floor(R.GetMediaTrackInfo_Value(tr, "IP_TRACKNUMBER")) } end
  table.sort(list, function(x, y) return x.n > y.n end)
  for _, e in ipairs(list) do
    local depth = math.floor(R.GetMediaTrackInfo_Value(e.tr, "I_FOLDERDEPTH"))
    local prev = e.n >= 2 and R.GetTrack(0, e.n - 2) or nil
    if depth < 0 and prev then
      R.SetMediaTrackInfo_Value(prev, "I_FOLDERDEPTH", math.floor(R.GetMediaTrackInfo_Value(prev, "I_FOLDERDEPTH")) + depth)
    end
    R.DeleteTrack(e.tr)
  end
  return { deleted = #list }
end

-- kind: mono | stereo | midi | none. monitor: 0 off, 1 on, 2 auto (tape style). Returns what REAPER now reports.
function ops.set_input(a)
  local trs, c, m = resolve_tracks(a.guids)
  if not trs then return err(c, m) end
  local v
  if a.kind == "mono" or a.kind == "stereo" then
    local ch = math.floor(tonumber(a.channel) or 0)
    local n = R.GetNumAudioInputs and R.GetNumAudioInputs() or 0
    local last = ch + (a.kind == "stereo" and 1 or 0)
    if ch < 1 or (n > 0 and last > n) then return err("bad_args", "The device has " .. n .. " inputs") end
    v = (ch - 1) | (a.kind == "stereo" and 1024 or 0)
  elseif a.kind == "midi" then
    v = 4096 | ((math.floor(tonumber(a.midi_device) or 63) & 63) << 5) | (math.floor(tonumber(a.midi_channel) or 0) & 31)
  elseif a.kind == "none" then
    v = -1
  elseif a.kind ~= nil then
    return err("bad_args", "set_input: unknown kind " .. tostring(a.kind))
  end
  local out = {}
  for _, tr in ipairs(trs) do
    if v then R.SetMediaTrackInfo_Value(tr, "I_RECINPUT", v) end
    if a.monitor ~= nil then R.SetMediaTrackInfo_Value(tr, "I_RECMON", a.monitor) end
    local info = input_of(tr)
    info.guid, info.name = R.GetTrackGUID(tr), track_name_of(tr)
    out[#out + 1] = info
  end
  return { device = audio_in_device(), tracks = out }
end

-- record modes. The toggle state of each "set record mode" action says which one is on.
local B3B = {}
B3B.MODES = { { "normal", "rec_normal" }, { "punch_time", "rec_punch_time" }, { "punch_items", "rec_punch_items" } }
function B3B.read_mode()
  local mode
  for _, mk in ipairs(B3B.MODES) do
    local id = find_action(mk[2])
    if id and R.GetToggleCommandState(id) == 1 then mode = mk[1] end
  end
  local pre = find_action("preroll")
  return { mode = mode, loop = R.GetSetRepeatEx(0, -1) == 1,
           pre_roll = pre and (R.GetToggleCommandState(pre) == 1) or nil }
end

function ops.record_mode(a)
  if (R.GetPlayState() & 4) ~= 0 then return err("refused", "recording is running") end
  if a.mode == "normal" or a.mode == "punch_time" or a.mode == "punch_items" then
    local key = a.mode == "normal" and "rec_normal" or a.mode == "punch_time" and "rec_punch_time" or "rec_punch_items"
    local id, c, m = need_action(key)
    if not id then return err(c, m) end
    if a.mode == "punch_time" then
      local s, e = R.GetSet_LoopTimeRange2(0, false, false, 0, 0, false)
      if not e or e <= s then return err("refused", "no time selection to punch in") end
    end
    R.Main_OnCommand(id, 0)
  elseif a.mode == "loop" then
    R.GetSetRepeatEx(0, 1)
  elseif a.mode ~= nil then
    return err("bad_args", "record_mode: unknown mode " .. tostring(a.mode))
  end
  if a.pre_roll ~= nil then
    local id, c, m = need_action("preroll")
    if not id then return err(c, m) end
    if (R.GetToggleCommandState(id) == 1) ~= a.pre_roll then R.Main_OnCommand(id, 0) end
  end
  if a.count_in ~= nil then
    local id, c, m = need_action(a.count_in and "countin_on" or "countin_off")
    if not id then return err(c, m) end
    R.Main_OnCommand(id, 0)
  end
  if a.new_takes ~= nil then
    local key = a.new_takes == "lanes" and "takes_lanes" or a.new_takes == "layers" and "takes_layers" or "takes_overwrite"
    local id, c, m = need_action(key)
    if not id then return err(c, m) end
    R.Main_OnCommand(id, 0)
  end
  local r = B3B.read_mode()
  r.count_in = a.count_in
  return r
end

-- takes. Items of the named tracks (guids), else the selected items.
function B3B.items_for(a)
  local out = {}
  if type(a.guids) == "table" and #a.guids > 0 then
    local trs, c, m = resolve_tracks(a.guids)
    if not trs then return nil, c, m end
    for _, tr in ipairs(trs) do
      for i = 0, R.CountTrackMediaItems(tr) - 1 do out[#out + 1] = R.GetTrackMediaItem(tr, i) end
    end
  else
    out = selected_items()
  end
  return out
end

function ops.take_info(a)
  local items, c, m = B3B.items_for(a)
  if not items then return err(c, m) end
  local most = 0
  for _, it in ipairs(items) do most = math.max(most, R.CountTakes(it)) end
  return { items = #items, max_takes = most }
end

function ops.take_action(a)
  local key = ({ next = "take_next", previous = "take_prev", delete_active = "take_delete", crop = "take_crop" })[a.action]
  if not key then return err("bad_args", "take_action: unknown action " .. tostring(a.action)) end
  local items, c, m = B3B.items_for(a)
  if not items then return err(c, m) end
  if #items == 0 then return err("refused", "no items selected") end
  local id, c2, m2 = need_action(key)
  if not id then return err(c2, m2) end
  for i = 0, R.CountMediaItems(0) - 1 do R.SetMediaItemSelected(R.GetMediaItem(0, i), false) end
  for _, it in ipairs(items) do R.SetMediaItemSelected(it, true) end
  R.Main_OnCommand(id, 0)
  return { items = #items }
end

-- regions. start / end are positions ({bar}, {seconds}, {marker}); old_name renames or finds one.
function B3B.regions()
  local out, i = {}, 0
  while true do
    local ret, isrgn, pos, rgnend, nm, idx = R.EnumProjectMarkers3(0, i)
    if not ret or ret == 0 then break end
    if isrgn then out[#out + 1] = { name = nm or "", pos = pos, rgnend = rgnend, idx = idx } end
    i = i + 1
  end
  return out
end

function B3B.find_region(name)
  local want, list = tostring(name or ""):lower(), B3B.regions()
  for _, e in ipairs(list) do if e.name:lower() == want then return e, list end end
  for _, e in ipairs(list) do if want ~= "" and e.name:lower():find(want, 1, true) then return e, list end end
  return nil, list
end

function ops.region(a)
  local act = a.action
  local s, e, c, m
  if act == "add" or act == "from_markers" then
    s, c, m = resolve_pos(a.start)
    if not s then return err(c, m) end
    e, c, m = resolve_pos(a["end"])
    if not e then return err(c, m) end
  elseif act == "from_time_selection" then
    s, e = R.GetSet_LoopTimeRange2(0, false, false, 0, 0, false)
    if not e or e <= s then return err("refused", "no time selection") end
  elseif act == "from_items" then
    for _, it in ipairs(selected_items()) do
      local p = R.GetMediaItemInfo_Value(it, "D_POSITION")
      local q = p + R.GetMediaItemInfo_Value(it, "D_LENGTH")
      s, e = math.min(s or p, p), math.max(e or q, q)
    end
    if not s then return err("refused", "no items selected") end
  end
  if s then
    if e <= s then return err("bad_args", "the region end must be after its start") end
    local _, list = B3B.find_region("")
    local idx = R.AddProjectMarker2(0, true, s, e, a.name or ("Region " .. (#list + 1)), -1, 0)
    if idx < 0 then return err("refused", "REAPER refused to add the region") end
    return { start = round(s, 3), ["end"] = round(e, 3), regions = #list + 1 }
  end
  local r, list = B3B.find_region(act == "rename" and a.old_name or a.name)
  if not r then return err("not_found", "region not found") end
  if act == "delete" then
    R.DeleteProjectMarker(0, r.idx, true)
    return { regions = #list - 1, name = r.name }
  elseif act == "goto" then
    R.SetEditCurPos(r.pos, true, true)
    return { time = round(r.pos, 3), name = r.name }
  elseif act == "rename" then
    if not a.name or a.name == "" then return err("bad_args", "region rename needs a new name") end
    R.SetProjectMarker3(0, r.idx, true, r.pos, r.rgnend, a.name, 0)
    return { regions = #list, name = a.name }
  end
  return err("bad_args", "region: unknown action " .. tostring(act))
end

-- tempo and time signature. No position = from the start of the project (a tempo change alone with no marker uses the project tempo).
function ops.set_tempo(a)
  local bpm, num, den = a.bpm, a.num, a.den
  if bpm ~= nil and (type(bpm) ~= "number" or bpm < 20 or bpm > 400) then return err("bad_args", "the tempo must be 20 to 400 BPM") end
  local pos = 0
  if a.at ~= nil then
    local c, m
    pos, c, m = resolve_pos(a.at)
    if not pos then return err(c, m) end
  end
  if num == nil and den == nil and a.at == nil then
    if bpm == nil then return err("bad_args", "set_tempo needs a tempo or a time signature") end
    R.SetCurrentBPM(0, bpm, true)
  else
    local n0, d0, b0 = R.TimeMap_GetTimeSigAtTime(0, pos)
    R.SetTempoTimeSigMarker(0, -1, pos, -1, -1, bpm or b0, num or n0, den or d0, false)
  end
  local n1, d1, b1 = R.TimeMap_GetTimeSigAtTime(0, pos)
  return { bpm = round(b1, 3), num = n1, den = d1, at = round(pos, 3) }
end

-- mode: 0 trim, 1 read, 2 touch, 3 write, 4 latch. global: the override (-1 none, 6 bypass), or nil for per-track modes.
function ops.set_automation_mode(a)
  if a.global ~= nil then
    R.SetGlobalAutomationOverride(a.global)
    return { global = a.global }
  end
  local trs, c, m = resolve_tracks(a.guids)
  if not trs then return err(c, m) end
  if type(a.mode) ~= "number" or a.mode < 0 or a.mode > 4 then return err("bad_args", "set_automation_mode: mode must be 0 to 4") end
  for _, tr in ipairs(trs) do R.SetTrackAutomationMode(tr, a.mode) end
  return { changed = #trs, mode = a.mode }
end

------------------------------------------------------------------------------------------
-- batch 3 part C: item nudge and fades, master, cue mix, templates and tabs, freeze and print.
-- Python asks for every confirm first; these ops validate and do.
------------------------------------------------------------------------------------------
local B3C = { job = nil, last = nil }

-- Items of the named tracks (guids), else the selected items.
function B3C.items(a)
  if type(a.guids) == "table" and #a.guids > 0 then return B3B.items_for(a) end
  return selected_items()
end

-- action: nudge (amount signed, unit ms|seconds|samples|beats|bars) | fade (fade_in / fade_out in ms, shape) | crossfade (overlaps on a track).
-- Locked items (C_LOCK) are skipped and counted.
function ops.items_edit(a)
  local items, c, m = B3C.items(a)
  if not items then return err(c, m) end
  if #items == 0 then return err("refused", "no items selected") end
  local moved, locked = 0, 0
  if a.action == "nudge" then
    local amount, unit = tonumber(a.amount), a.unit or "ms"
    if not amount then return err("bad_args", "items_edit: amount must be a number") end
    local srate = R.GetSetProjectInfo(0, "PROJECT_SRATE", 0, false)
    if unit == "samples" and (not srate or srate <= 0) then srate = 48000 end
    for _, it in ipairs(items) do
      if R.GetMediaItemInfo_Value(it, "C_LOCK") > 0 then
        locked = locked + 1
      else
        local pos = R.GetMediaItemInfo_Value(it, "D_POSITION")
        local np
        if unit == "ms" then np = pos + amount / 1000
        elseif unit == "seconds" then np = pos + amount
        elseif unit == "samples" then np = pos + amount / srate
        elseif unit == "beats" or unit == "bars" then
          local _, _, cml, fullbeats = R.TimeMap2_timeToBeats(0, pos)
          np = R.TimeMap2_beatsToTime(0, fullbeats + amount * (unit == "bars" and cml or 1))
        else return err("bad_args", "items_edit: unit must be ms, seconds, samples, beats or bars") end
        R.SetMediaItemInfo_Value(it, "D_POSITION", math.max(0, np))
        moved = moved + 1
      end
    end
  elseif a.action == "fade" then
    for _, it in ipairs(items) do
      if a.fade_in ~= nil then R.SetMediaItemInfo_Value(it, "D_FADEINLEN", a.fade_in / 1000) end
      if a.fade_out ~= nil then R.SetMediaItemInfo_Value(it, "D_FADEOUTLEN", a.fade_out / 1000) end
      if a.shape ~= nil then
        R.SetMediaItemInfo_Value(it, "C_FADEINSHAPE", a.shape)
        R.SetMediaItemInfo_Value(it, "C_FADEOUTSHAPE", a.shape)
      end
      moved = moved + 1
    end
  elseif a.action == "crossfade" then
    local by = {}
    for _, it in ipairs(items) do
      local tr = R.GetMediaItemTrack(it)
      by[tr] = by[tr] or {}
      by[tr][#by[tr] + 1] = it
    end
    for _, list in pairs(by) do
      table.sort(list, function(x, y) return R.GetMediaItemInfo_Value(x, "D_POSITION") < R.GetMediaItemInfo_Value(y, "D_POSITION") end)
      for i = 1, #list - 1 do
        local x, y = list[i], list[i + 1]
        local over = R.GetMediaItemInfo_Value(x, "D_POSITION") + R.GetMediaItemInfo_Value(x, "D_LENGTH") - R.GetMediaItemInfo_Value(y, "D_POSITION")
        if over > 0.0005 then
          R.SetMediaItemInfo_Value(x, "D_FADEOUTLEN", over)
          R.SetMediaItemInfo_Value(y, "D_FADEINLEN", over)
          moved = moved + 1
        end
      end
    end
    if moved == 0 then return err("refused", "no overlapping items") end
  else
    return err("bad_args", "items_edit: unknown action " .. tostring(a.action))
  end
  R.UpdateArrange()
  return { items = #items, changed = moved, locked = locked }
end

-- master: action read | volume (db) | mute (mute true/false). Meter peak is the hold value since REAPER cleared it.
function ops.master(a)
  local tr = R.GetMasterTrack(0)
  if a.action == "volume" then
    if type(a.db) ~= "number" then return err("bad_args", "master: db must be a number") end
    R.SetMediaTrackInfo_Value(tr, "D_VOL", db_to_amp(a.db))
  elseif a.action == "mute" then
    R.SetMediaTrackInfo_Value(tr, "B_MUTE", a.mute and 1 or 0)
  elseif a.action ~= "read" then
    return err("bad_args", "master: unknown action " .. tostring(a.action))
  end
  local peak
  for ch = 0, 1 do
    local v = R.Track_GetPeakHoldDB(tr, ch, a.clear == true)       -- dB x 0.01 per the API
    if v then peak = math.max(peak or -1e9, v / 100) end
  end
  if peak and peak <= -150 then peak = nil end
  return { volume_db = round(amp_to_db(R.GetMediaTrackInfo_Value(tr, "D_VOL")), 2),
           muted = R.GetMediaTrackInfo_Value(tr, "B_MUTE") > 0, peak_db = peak and round(peak, 2) or nil }
end

function ops.master_info(_) return ops.master({ action = "read" }) end       -- the same read, as a read op (no undo point)

-- READ: hardware outputs of the open device, for the cue mix plan.
function ops.output_info(_)
  local n = R.GetNumAudioOutputs and R.GetNumAudioOutputs() or 0
  local names = {}
  for i = 0, math.min(n, 64) - 1 do names[#names + 1] = R.GetOutputChannelName(i) or ("Output " .. (i + 1)) end
  return { count = n, names = names }
end

-- cue mix: a new track that does not feed the master, pre-fader sends from the sources, optional hardware output pair.
function ops.cue_mix(a)
  local srcs, c, m = resolve_tracks(a.sources or {})
  if not srcs or #srcs == 0 then return err(c or "bad_args", m or "cue_mix: sources required") end
  local pair = a.hw_out and math.floor(tonumber(a.hw_out)) or nil
  if pair then
    local n = R.GetNumAudioOutputs and R.GetNumAudioOutputs() or 0
    if pair < 1 or pair * 2 > n then return err("bad_args", "The device has " .. n .. " outputs") end
  end
  local at = R.CountTracks(0)
  R.InsertTrackAtIndex(at, true)
  local bus = R.GetTrack(0, at)
  R.GetSetMediaTrackInfo_String(bus, "P_NAME", a.name or "Cue", true)
  R.SetMediaTrackInfo_Value(bus, "B_MAINSEND", 0)
  local db = tonumber(a.level_db) or 0
  local mode = a.pre_fader == false and SEND_MODE.post or SEND_MODE.post_fx          -- post-FX, pre-fader
  for _, s in ipairs(srcs) do
    local idx = R.CreateTrackSend(s, bus)
    R.SetTrackSendInfo_Value(s, 0, idx, "D_VOL", db_to_amp(db))
    R.SetTrackSendInfo_Value(s, 0, idx, "I_SENDMODE", mode)
  end
  local out = nil
  if pair then
    local idx = R.CreateTrackSend(bus, nil)
    R.SetTrackSendInfo_Value(bus, 1, idx, "I_DSTCHAN", (pair - 1) * 2)
    out = (R.GetOutputChannelName((pair - 1) * 2) or "") .. " / " .. (R.GetOutputChannelName((pair - 1) * 2 + 1) or "")
  end
  return { guid = R.GetTrackGUID(bus), name = track_name_of(bus), sources = #srcs, hw_out = out, pre_fader = a.pre_fader ~= false }
end

-- templates: READ the template folders, then open one. Never replaces the active project: a project template opens in a NEW tab.
function ops.list_templates(_)
  local out = { project = {}, track = {} }
  for kind, sub, ext in (function()
    local i = 0
    local spec = { { "project", "ProjectTemplates", "%.rpp$" }, { "track", "TrackTemplates", "%.rtracktemplate$" } }
    return function() i = i + 1; if spec[i] then return spec[i][1], spec[i][2], spec[i][3] end end
  end)() do
    local dir, i = R.GetResourcePath() .. "/" .. sub, 0
    while i < 500 do
      local f = R.EnumerateFiles(dir, i)
      if not f then break end
      if f:lower():find(ext) then out[kind][#out[kind] + 1] = (f:gsub("%.[^.]+$", "")) end
      i = i + 1
    end
  end
  return out
end

function ops.template_open(a)
  local sub = a.kind == "project" and "ProjectTemplates" or "TrackTemplates"
  if a.kind ~= "project" and a.kind ~= "track" then return err("bad_args", "template_open: kind must be project or track") end
  local path = R.GetResourcePath() .. "/" .. sub .. "/" .. tostring(a.name) .. (a.kind == "project" and ".RPP" or ".RTrackTemplate")
  if not R.file_exists(path) then return err("not_found", "no template called " .. tostring(a.name)) end
  if a.kind == "project" then
    local id, c, m = need_action("new_tab")
    if not id then return err(c, m) end
    R.Main_OnCommand(id, 0)                        -- an empty new tab: the open cannot replace or prompt about the current project
    R.Main_openProject("template:" .. path)
    return { tab = true, path = path }
  end
  local before = R.CountTracks(0)
  R.Main_openProject(path)                         -- a .RTrackTemplate is added to the open project
  return { added = R.CountTracks(0) - before, path = path }
end

-- tabs: next | prev | index (1-based). Switching a tab never saves or closes anything.
function ops.project_tab(a)
  local list, i = {}, 0
  while true do
    local p = R.EnumProjects(i)
    if not p then break end
    list[#list + 1] = p
    i = i + 1
  end
  if #list < 2 then return err("refused", "there is only one project open") end
  local cur = 1
  local act = R.EnumProjects(-1)
  for k, p in ipairs(list) do if p == act then cur = k end end
  local to = a.index and math.floor(a.index) or (a.action == "prev" and (cur - 2) % #list + 1 or cur % #list + 1)
  if to < 1 or to > #list then return err("bad_args", "there are " .. #list .. " projects open") end
  R.SelectProjectInstance(list[to])
  local _, path = R.EnumProjects(-1)
  return { index = to, count = #list, path = path or "" }
end

-- freeze / print: long. freeze_start answers at once; M.step runs the job after the answer is written; freeze_status is polled.
B3C.FREEZE = { stereo = "freeze_stereo", mono = "freeze_mono", unfreeze = "unfreeze", print_fx = "apply_fx" }

function ops.freeze_start(a)
  local key = B3C.FREEZE[a.mode]
  if not key then return err("bad_args", "freeze_start: mode must be stereo, mono, unfreeze or print_fx") end
  local trs, c, m = resolve_tracks(a.guids or {})
  if not trs or #trs == 0 then return err(c or "bad_args", m or "freeze_start: guids required") end
  if B3C.job and B3C.job.state == "running" then return err("refused", "a freeze is already running") end
  if (R.GetPlayState() & 5) ~= 0 then return err("refused", "stop the transport first") end
  local id, c2, m2 = need_action(key)
  if not id then return err(c2, m2) end
  B3C.job = { state = "queued", id = id, tracks = trs, mode = a.mode, n = #trs, t0 = R.time_precise() }
  return { started = true, tracks = #trs, mode = a.mode }
end

function B3C.run_job()
  local j = B3C.job
  if not j or j.state ~= "queued" then return end
  j.state = "running"
  local want = {}
  for _, tr in ipairs(j.tracks) do want[tr] = true end
  for i = 0, R.CountTracks(0) - 1 do
    local tr = R.GetTrack(0, i)
    R.SetTrackSelected(tr, want[tr] == true)
  end
  if j.mode == "print_fx" then
    for i = 0, R.CountMediaItems(0) - 1 do
      local it = R.GetMediaItem(0, i)
      R.SetMediaItemSelected(it, want[R.GetMediaItemTrack(it)] == true)
    end
  end
  R.Undo_BeginBlock2(0)
  local ok, e = pcall(R.Main_OnCommand, j.id, 0)
  R.Undo_EndBlock2(0, "Voice: " .. j.mode .. " " .. j.n .. " tracks", -1)
  j.state = ok and "done" or "failed"
  j.error = (not ok) and tostring(e) or nil
  j.seconds = round(R.time_precise() - j.t0, 1)
end

function ops.freeze_status(_)
  local j = B3C.job
  if not j then return { state = "none" } end
  return { state = j.state, mode = j.mode, tracks = j.n, seconds = j.seconds, error = j.error }
end

------------------------------------------------------------------------------------------
-- batch 2 part 2: items, edits, review regions, EQ bands, mic baseline
------------------------------------------------------------------------------------------
local B3 = {}

local function take_guid(take)
  local _, g = R.GetSetMediaItemTakeInfo_String(take, "GUID", "", false)
  return g
end

-- READ: items on tracks (guids), or on the selected tracks. Everything Python needs to read the audio itself.
function ops.list_items(a)
  local trs = {}
  if type(a.guids) == "table" then
    local t, c, m = resolve_tracks(a.guids)
    if not t then return err(c, m) end
    trs = t
  else
    for i = 0, R.CountTracks(0) - 1 do
      local tr = R.GetTrack(0, i)
      if R.GetMediaTrackInfo_Value(tr, "I_SELECTED") > 0 then trs[#trs + 1] = tr end
    end
  end
  local out, tracks = {}, {}
  for _, tr in ipairs(trs) do
    local tg = R.GetTrackGUID(tr)
    tracks[#tracks + 1] = { guid = tg, name = track_name_of(tr), play_offset = R.GetMediaTrackInfo_Value(tr, "D_PLAY_OFFSET"),
                            play_offset_flag = math.floor(R.GetMediaTrackInfo_Value(tr, "I_PLAY_OFFSET_FLAG")),
                            phase = R.GetMediaTrackInfo_Value(tr, "B_PHASE") > 0 }
    for i = 0, R.CountTrackMediaItems(tr) - 1 do
      local item = R.GetTrackMediaItem(tr, i)
      local e = {
        guid = item_guid(item), track = tg, track_name = track_name_of(tr),
        pos = R.GetMediaItemInfo_Value(item, "D_POSITION"), len = R.GetMediaItemInfo_Value(item, "D_LENGTH"),
        vol = R.GetMediaItemInfo_Value(item, "D_VOL"), mute = R.GetMediaItemInfo_Value(item, "B_MUTE") > 0,
        locked = R.GetMediaItemInfo_Value(item, "C_LOCK") > 0, selected = R.IsMediaItemSelected(item) and true or false,
        fadein = R.GetMediaItemInfo_Value(item, "D_FADEINLEN"), fadeout = R.GetMediaItemInfo_Value(item, "D_FADEOUTLEN"),
      }
      local take = R.GetActiveTake(item)
      if not take then
        e.empty = true
      else
        e.take = take_guid(take)
        e.startoffs = R.GetMediaItemTakeInfo_Value(take, "D_STARTOFFS")
        e.playrate = R.GetMediaItemTakeInfo_Value(take, "D_PLAYRATE")
        e.take_vol = R.GetMediaItemTakeInfo_Value(take, "D_VOL")
        e.stretch_markers = R.GetTakeNumStretchMarkers(take)
        e.take_fx = R.TakeFX_GetCount(take)
        e.midi = R.TakeIsMIDI(take) and true or false
        local src = R.GetMediaItemTake_Source(take)
        if src then
          e.file = R.GetMediaSourceFileName(src)
          e.source_type = R.GetMediaSourceType(src)
          e.channels = R.GetMediaSourceNumChannels(src)
          e.samplerate = R.GetMediaSourceSampleRate(src)
          local is_section, _, _, rev = R.PCM_Source_GetSectionInfo(src)
          e.section = is_section and true or false
          e.reversed = rev and true or false
        end
      end
      out[#out + 1] = e
    end
  end
  return { items = out, tracks = tracks }
end

-- apply_edits ---------------------------------------------------------------------------------------
-- edits run in order inside one undo block (the handler's). An item is a guid string or {ref = "<split id>", piece = n}
-- (n counts from 1, left to right). Everything that can be checked is checked before the first write.
B3.TRACK_KEYS = { D_PLAY_OFFSET = true, I_PLAY_OFFSET_FLAG = true, B_PHASE = true }

B3.cache = {}                                          -- guid -> item, built once per apply_edits (a project can have thousands)
function B3.build_cache()
  B3.cache = {}
  for i = 0, R.CountMediaItems(0) - 1 do
    local it = R.GetMediaItem(0, i)
    B3.cache[item_guid(it)] = it
  end
end

function B3.find_item(guid) return B3.cache[guid] end

function B3.validate(edits)
  local pieces = {}                                   -- split id -> number of pieces
  local function check_item(spec)
    if type(spec) == "string" then
      if not B3.find_item(spec) then return nil, "item not found: " .. spec end
      return true
    end
    if type(spec) == "table" and spec.ref then
      local n = pieces[spec.ref]
      if not n then return nil, "unknown split id " .. tostring(spec.ref) end
      if type(spec.piece) ~= "number" or spec.piece < 1 or spec.piece > n then
        return nil, "split " .. spec.ref .. " has " .. n .. " pieces, not piece " .. tostring(spec.piece)
      end
      return true
    end
    return nil, "item must be a guid or {ref, piece}"
  end
  for i, e in ipairs(edits) do
    local k = e.kind
    if k == "item_split" then
      if type(e.at) ~= "table" or #e.at == 0 or type(e.id) ~= "string" then return nil, "edit " .. i .. ": item_split needs id and at" end
      local ok, why = check_item(e.item)
      if not ok then return nil, "edit " .. i .. ": " .. why end
      if type(e.item) == "string" then
        local it = B3.find_item(e.item)
        local p, l = R.GetMediaItemInfo_Value(it, "D_POSITION"), R.GetMediaItemInfo_Value(it, "D_LENGTH")
        local prev = p
        for _, t in ipairs(e.at) do
          if type(t) ~= "number" or t <= prev or t >= p + l then return nil, "edit " .. i .. ": split times must rise and lie inside the item" end
          prev = t
        end
      end
      pieces[e.id] = #e.at + 1
    elseif k == "item_set" or k == "item_move" or k == "item_trim" or k == "item_delete" then
      local ok, why = check_item(e.item)
      if not ok then return nil, "edit " .. i .. ": " .. why end
      for _, f in ipairs({ "vol_mul", "fade_in", "fade_out", "delta_s", "left_s", "right_s" }) do
        if e[f] ~= nil and type(e[f]) ~= "number" then return nil, "edit " .. i .. ": " .. f .. " must be a number" end
      end
    elseif k == "track_set" then
      if not one_track(e.guid) then return nil, "edit " .. i .. ": track not found" end
      for key, v in pairs(e.set or {}) do
        if not B3.TRACK_KEYS[key] or type(v) ~= "number" then return nil, "edit " .. i .. ": cannot set " .. tostring(key) end
      end
    elseif k == "region_delete" then
      if type(e.prefix) ~= "string" or e.prefix == "" then return nil, "edit " .. i .. ": region_delete needs a prefix" end
    elseif k == "stretch_markers" then
      local ok, why = check_item(e.item)
      if not ok then return nil, "edit " .. i .. ": " .. why end
      if type(e.markers) ~= "table" or #e.markers == 0 then return nil, "edit " .. i .. ": stretch_markers needs markers" end
      for _, mk in ipairs(e.markers) do
        if type(mk[1]) ~= "number" or type(mk[2]) ~= "number" then return nil, "edit " .. i .. ": marker must be [pos, srcpos]" end
      end
    else
      return nil, "edit " .. i .. ": unknown kind " .. tostring(k)
    end
  end
  return true
end

function ops.apply_edits(a)
  if type(a.edits) ~= "table" or #a.edits == 0 then return err("bad_args", "apply_edits: edits must be a list") end
  B3.build_cache()
  local ok, why = B3.validate(a.edits)
  if not ok then return err("bad_args", why) end
  local made, ctx = { split = 0, set = 0, moved = 0, trimmed = 0, deleted = 0, tracks = 0, regions = 0 }, {}
  local function item_of(spec)
    if type(spec) == "string" then return B3.find_item(spec) end
    return B3.find_item(ctx[spec.ref][spec.piece])
  end
  for _, e in ipairs(a.edits) do
    local k = e.kind
    if k == "item_split" then
      local item = item_of(e.item)
      local first = item_guid(item)
      local guids = { first }
      for i = #e.at, 1, -1 do                          -- right to left: earlier times stay valid
        local right = R.SplitMediaItem(item, e.at[i])
        if not right then return err("refused", "REAPER would not split at " .. e.at[i]) end
        local rg = item_guid(right)
        B3.cache[rg] = right
        table.insert(guids, 2, rg)
        made.split = made.split + 1
      end
      ctx[e.id] = guids
    elseif k == "item_set" then
      local item = item_of(e.item)
      if e.vol_mul ~= nil then
        R.SetMediaItemInfo_Value(item, "D_VOL", R.GetMediaItemInfo_Value(item, "D_VOL") * e.vol_mul)
      end
      if e.fade_in ~= nil then R.SetMediaItemInfo_Value(item, "D_FADEINLEN", e.fade_in) end
      if e.fade_out ~= nil then R.SetMediaItemInfo_Value(item, "D_FADEOUTLEN", e.fade_out) end
      made.set = made.set + 1
    elseif k == "item_move" then
      local item = item_of(e.item)
      local p = R.GetMediaItemInfo_Value(item, "D_POSITION") + e.delta_s
      R.SetMediaItemInfo_Value(item, "D_POSITION", math.max(0, p))
      made.moved = made.moved + 1
    elseif k == "item_trim" then
      local item = item_of(e.item)
      local take = R.GetActiveTake(item)
      local l, r = e.left_s or 0, e.right_s or 0
      local pos, len = R.GetMediaItemInfo_Value(item, "D_POSITION"), R.GetMediaItemInfo_Value(item, "D_LENGTH")
      if l + r < len then
        R.SetMediaItemInfo_Value(item, "D_POSITION", pos + l)
        R.SetMediaItemInfo_Value(item, "D_LENGTH", len - l - r)
        if take and l ~= 0 then
          R.SetMediaItemTakeInfo_Value(take, "D_STARTOFFS",
            R.GetMediaItemTakeInfo_Value(take, "D_STARTOFFS") + l * R.GetMediaItemTakeInfo_Value(take, "D_PLAYRATE"))
        end
        made.trimmed = made.trimmed + 1
      end
    elseif k == "item_delete" then
      local item = item_of(e.item)
      local dg = item_guid(item)
      R.DeleteTrackMediaItem(R.GetMediaItemTrack(item), item)
      B3.cache[dg] = nil
      made.deleted = made.deleted + 1
    elseif k == "track_set" then
      local tr = one_track(e.guid)
      for key, v in pairs(e.set or {}) do R.SetMediaTrackInfo_Value(tr, key, v) end
      made.tracks = made.tracks + 1
    elseif k == "region_delete" then                         -- regions AND markers with that name prefix
      local list, i = {}, 0
      while true do
        local ret, isrgn, _, _, name, idx = R.EnumProjectMarkers3(0, i)
        if not ret or ret == 0 then break end
        if (name or ""):sub(1, #e.prefix) == e.prefix then list[#list + 1] = { idx, isrgn } end
        i = i + 1
      end
      for _, x in ipairs(list) do R.DeleteProjectMarker(0, x[1], x[2]) end
      made.regions = made.regions + #list
    elseif k == "stretch_markers" then
      local take = R.GetActiveTake(item_of(e.item))
      for _, mk in ipairs(e.markers) do R.SetTakeStretchMarker(take, -1, mk[1], mk[2]) end
      local it = item_of(e.item)
      R.MarkTrackItemsDirty(R.GetMediaItemTrack(it), it)
      made.stretch = (made.stretch or 0) + #e.markers
    end
  end
  R.UpdateArrange()
  return made
end

-- review regions: add, or clear by name prefix. One undo block either way.
function ops.review_markers(a)
  local cleared, added = 0, 0
  if a.clear_prefix then
    local nums, i = {}, 0
    while true do
      local ret, isrgn, _, _, name, idx = R.EnumProjectMarkers3(0, i)
      if not ret or ret == 0 then break end
      if (name or ""):sub(1, #a.clear_prefix) == a.clear_prefix then nums[#nums + 1] = { idx, isrgn } end
      i = i + 1
    end
    for _, n in ipairs(nums) do R.DeleteProjectMarker(0, n[1], n[2]) end
    cleared = #nums
  end
  for _, r in ipairs(a.regions or {}) do
    if type(r.start) ~= "number" or (not r.marker and (type(r["end"]) ~= "number" or r["end"] <= r.start)) then return err("bad_args", "bad region") end
    local col = color_arg(r.color) or 0
    R.AddProjectMarker2(0, not r.marker, r.start, r.marker and r.start or r["end"], tostring(r.name or ""), -1, col)
    added = added + 1
  end
  R.UpdateArrange()
  return { cleared = cleared, added = added }
end

-- several ReaEQ bands in one undo block; adds a ReaEQ first when the track has none (ensure_fx = true)
function ops.add_eq_bands(a)
  local groups = a.tracks or { { guid = a.guid, bands = a.bands } }
  if type(groups) ~= "table" or #groups == 0 then return err("bad_args", "add_eq_bands: give tracks, or guid and bands") end
  local fxname, out = a.fx or "ReaEQ", {}
  for _, g in ipairs(groups) do                                   -- check everything before the first write
    if type(g.bands) ~= "table" or #g.bands == 0 then return err("bad_args", "add_eq_bands: bands must be a list") end
    local tr, c, m = one_track(g.guid)
    if not tr then return err(c, m) end
    if not find_fx(tr, fxname) and not a.ensure_fx then return err("not_found", fxname .. " not on track") end
  end
  for _, g in ipairs(groups) do
    local tr = one_track(g.guid)
    if not find_fx(tr, fxname) then
      local r, c2, m2 = ops.add_fx({ guid = g.guid, fx = fxname })
      if not r then return err(c2, m2) end
    end
    local done = {}
    for _, b in ipairs(g.bands) do
      local r, c2, m2 = ops.add_eq_band({ guid = g.guid, fx = fxname, band_type = b.band_type, freq_hz = b.freq_hz,
                                          gain_db = b.gain_db, q = b.q })
      if not r then return err(c2, tostring(m2) .. " (after " .. #done .. " bands on " .. track_name_of(tr) .. "; press undo once to remove them)") end
      done[#done + 1] = { band = r.band, how = r.band_how }
    end
    out[#out + 1] = { track = track_name_of(tr), bands = done, fx_index = find_fx(tr, fxname) }
  end
  return { tracks = out }
end

-- the label of the newest undo point (the smoke --auto mode undoes its own steps by watching this)
function ops.undo_info(_)
  return { top = R.Undo_CanUndo2(0) or "" }
end

-- project extension state: the mic baseline lives inside the project file
function ops.mic_baseline_get(_)
  local ok, v = R.GetProjExtState(0, "reaper_voice", "mic_baseline")
  return { found = ok and ok > 0 and v ~= "", data = (ok and ok > 0) and v or "" }
end

function ops.mic_baseline_set(a)
  if type(a.data) ~= "string" then return err("bad_args", "mic_baseline_set: data must be a string") end
  R.SetProjExtState(0, "reaper_voice", "mic_baseline", a.data)
  return { saved = #a.data }
end

------------------------------------------------------------------------------------------
-- batch 2 part 3: MIDI notes
------------------------------------------------------------------------------------------
local B4 = {}

-- A fingerprint of a take's notes. write_notes refuses when it changed since read_notes.
function B4.notes_hash(take)
  local _, n = R.MIDI_CountEvts(take)
  local acc = n
  for i = 0, n - 1 do
    local _, _, muted, s, e, ch, p, v = R.MIDI_GetNote(take, i)
    acc = (acc * 31 + math.floor(s) * 7 + math.floor(e) * 3 + p * 5 + v + ch + (muted and 1 or 0)) % 2147483647
  end
  return tostring(n) .. ":" .. tostring(acc)
end

function B4.take_of(guid)
  B3.build_cache()
  local item = B3.find_item(guid)
  if not item then return nil, "not_found", "item not found: " .. tostring(guid) end
  local take = R.GetActiveTake(item)
  if not take or not R.TakeIsMIDI(take) then return nil, "refused", "that item has no MIDI take" end
  return take, item
end

-- READ: every note of the given items, with project QN, seconds per QN at the note and the QN where its bar starts.
function ops.read_notes(a)
  if type(a.items) ~= "table" then return err("bad_args", "read_notes: items must be a list") end
  local out = {}
  for _, g in ipairs(a.items) do
    local take, item_or_code, msg = B4.take_of(g)
    if not take then return err(item_or_code, msg) end
    local ppq0 = R.MIDI_GetPPQPosFromProjQN(take, 0)
    local ppq_per_qn = R.MIDI_GetPPQPosFromProjQN(take, 1) - ppq0
    local _, n = R.MIDI_CountEvts(take)
    local notes = {}
    for i = 0, n - 1 do
      local _, sel, muted, s, e, ch, p, v = R.MIDI_GetNote(take, i)
      local qn = R.MIDI_GetProjQNFromPPQPos(take, s)
      local t = R.MIDI_GetProjTimeFromPPQPos(take, s)
      local spq = R.MIDI_GetProjTimeFromPPQPos(take, s + ppq_per_qn) - t
      local beats, _, _, _, den = R.TimeMap2_timeToBeats(0, t)
      notes[#notes + 1] = { i, s, e, ch, p, v, muted and true or false, sel and true or false, qn, t, spq, qn - beats * 4 / den }
      if i % 500 == 499 then write_heartbeat() end
    end
    local item = item_or_code
    out[#out + 1] = { item = g, ppq_per_qn = ppq_per_qn, hash = B4.notes_hash(take), notes = notes,
                      pos = R.GetMediaItemInfo_Value(item, "D_POSITION"), len = R.GetMediaItemInfo_Value(item, "D_LENGTH"),
                      start_ppq = R.MIDI_GetPPQPosFromProjTime(take, R.GetMediaItemInfo_Value(item, "D_POSITION")) }
  end
  return { takes = out }
end

-- WRITE: edits = [{item, hash, set = [[idx, start|null, end|null, vel|null, muted|null]], delete = [idx...]}]
function ops.write_notes(a)
  if type(a.edits) ~= "table" or #a.edits == 0 then return err("bad_args", "write_notes: edits must be a list") end
  local takes = {}
  for i, e in ipairs(a.edits) do                                   -- check every take and every index before writing
    local take, c, m = B4.take_of(e.item)
    if not take then return err(c, m) end
    if B4.notes_hash(take) ~= e.hash then return err("refused", "the notes changed since the plan was made") end
    local _, n = R.MIDI_CountEvts(take)
    for _, s in ipairs(e.set or {}) do
      if type(s[1]) ~= "number" or s[1] < 0 or s[1] >= n then return err("bad_args", "edit " .. i .. ": no note " .. tostring(s[1])) end
    end
    for _, d in ipairs(e.delete or {}) do
      if type(d) ~= "number" or d < 0 or d >= n then return err("bad_args", "edit " .. i .. ": no note " .. tostring(d)) end
    end
    takes[i] = take
  end
  local set, deleted = 0, 0
  for i, e in ipairs(a.edits) do
    local take = takes[i]
    R.MIDI_DisableSort(take)
    for _, s in ipairs(e.set or {}) do
      local st, en, vel, mu = s[2], s[3], s[4], s[5]
      if st ~= nil and st < 0 then st = 0 end
      R.MIDI_SetNote(take, s[1], nil, mu, st, en, nil, nil, vel and math.max(1, math.min(127, math.floor(vel))) or nil, true)
      set = set + 1
    end
    local del = {}
    for _, d in ipairs(e.delete or {}) do del[#del + 1] = d end
    table.sort(del, function(x, y) return x > y end)                -- highest first: lower indexes stay valid
    for _, d in ipairs(del) do R.MIDI_DeleteNote(take, d); deleted = deleted + 1 end
    R.MIDI_Sort(take)
    local item = B3.find_item(a.edits[i].item)
    R.MarkTrackItemsDirty(R.GetMediaItemTrack(item), item)   -- MIDI edits are not seen by the undo block without it
  end
  R.UpdateArrange()
  return { set = set, deleted = deleted }
end


-- WRITE (test helper for smoke --auto): a new MIDI item with notes. notes = [[qn_offset, qn_length, pitch, vel], ...]
function ops.create_midi_item(a)
  local tr, c, m = one_track(a.guid)
  if not tr then return err(c, m) end
  if type(a.pos) ~= "number" or type(a.len) ~= "number" or a.len <= 0 then return err("bad_args", "create_midi_item: pos and len") end
  local item = R.CreateNewMIDIItemInProj(tr, a.pos, a.pos + a.len, false)
  if not item then return err("refused", "REAPER would not create a MIDI item") end
  local take = R.GetActiveTake(item)
  local qn0 = R.TimeMap2_timeToQN(0, a.pos)
  for _, n in ipairs(a.notes or {}) do
    local s = R.MIDI_GetPPQPosFromProjQN(take, qn0 + n[1])
    local e = R.MIDI_GetPPQPosFromProjQN(take, qn0 + n[1] + n[2])
    R.MIDI_InsertNote(take, false, false, s, e, 0, math.floor(n[3]), math.floor(n[4]), true)
  end
  R.MIDI_Sort(take)
  R.MarkTrackItemsDirty(tr, item)        -- without this REAPER 7.58 records no undo point for the new item (seen live)
  R.UpdateArrange()
  return { item = item_guid(item), notes = #(a.notes or {}) }
end

-- Read-only: an effect's input/output pin counts, what each input pin is mapped to, and its parameters with their
-- display now. `words` (optional) adds the display at 0, 0.5 and 1 for parameters whose name contains one of them.
function ops.fx_io_info(a)
  local tr, c, m = one_track(a.guid)
  if not tr then return err(c, m) end
  local fx = a.fx_index
  if type(fx) ~= "number" or fx < 0 or fx >= R.TrackFX_GetCount(tr) then return err("not_found", "no such effect") end
  local _, raw = R.TrackFX_GetFXName(tr, fx, "")
  local _, ins, outs = R.TrackFX_GetIOSize(tr, fx)
  local function pins(is_out, n)
    local t = {}
    for p = 0, (n or 0) - 1 do
      local lo, hi = R.TrackFX_GetPinMappings(tr, fx, is_out, p)
      t[#t + 1] = { pin = p, lo = lo, hi = hi }
    end
    return t
  end
  local params, words = {}, a.words or {}
  for p = 0, R.TrackFX_GetNumParams(tr, fx) - 1 do
    if p >= (a.max_params or 400) then break end
    local nm = param_name(tr, fx, p)
    local _, disp = R.TrackFX_GetFormattedParamValue(tr, fx, p, "")
    local row = { index = p, name = nm, display = disp, norm = R.TrackFX_GetParamNormalized(tr, fx, p) }
    for _, w in ipairs(words) do
      if nm:lower():find(w, 1, true) then
        row.at = { display_at(tr, fx, p, 0.0), display_at(tr, fx, p, 0.5), display_at(tr, fx, p, 1.0) }
        break
      end
    end
    params[#params + 1] = row
  end
  return { name = raw, in_pins = ins, out_pins = outs, in_map = pins(0, ins), out_map = pins(1, outs),
           nchan = math.floor(R.GetMediaTrackInfo_Value(tr, "I_NCHAN")), params = params }
end

------------------------------------------------------------------------------------------
-- trim gain: "pull the drums down 3 dB" with ONE method on every track in every automation mode.
-- methods: trim_env (the track's Trim Volume envelope as one static point), fader (D_VOL). Moving the Volume envelope
-- points is separate (shift_volume) and only runs when asked for. A JS Volume Adjustment trim was tried and dropped: see FIX_C6_TRIM.md.
------------------------------------------------------------------------------------------
local TRIM = {}
TRIM.MAX_DB = 12

function TRIM.env(tr, create)
  local env = R.GetTrackEnvelopeByName(tr, "Trim Volume")
  if not env and create then
    local id = find_action("trim_env_toggle")
    if not id then return nil, "this REAPER has no action to show the Trim Volume envelope" end
    R.SetOnlyTrackSelected(tr)
    R.Main_OnCommand(id, 0)
    env = R.GetTrackEnvelopeByName(tr, "Trim Volume")
  end
  if not env then return nil end
  local _, act = R.GetSetEnvelopeInfo_String(env, "ACTIVE", "", false)
  if act ~= "1" then
    if not create then return nil end
    R.GetSetEnvelopeInfo_String(env, "ACTIVE", "1", true)
    R.GetSetEnvelopeInfo_String(env, "VISIBLE", "0", true)     -- stays active, no extra lane on the track
  end
  return env
end

-- Current static trim in dB: nil when the envelope is inactive or empty. Second value: the number of points.
function TRIM.env_db(tr)
  local env = TRIM.env(tr, false)
  if not env then return nil, 0 end
  local n = R.CountEnvelopePointsEx(env, -1)
  if n == 0 then return nil, 0 end
  local _, _, v = R.GetEnvelopePointEx(env, -1, 0)
  return amp_to_db(R.ScaleFromEnvelopeMode(R.GetEnvelopeScalingMode(env), v)), n
end

-- Apply `db` more gain through `method`. Returns a table, or nil, code, message. Nothing is written when it refuses.
function TRIM.apply(tr, db, method)
  local name = track_name_of(tr)
  if method == "fader" then
    local cur = amp_to_db(R.GetMediaTrackInfo_Value(tr, "D_VOL"))
    local new = math.max(-150, math.min(TRIM.MAX_DB, cur + db))
    R.SetMediaTrackInfo_Value(tr, "D_VOL", db_to_amp(new))
    return { track = name, via = "fader", now_db = round(new, 3) }
  elseif method == "trim_env" then
    local cur, n = TRIM.env_db(tr)
    if n > 1 then
      return nil, "refused", name .. " has its own automation on the Trim Volume envelope (" .. n .. " points). I will not rewrite it."
    end
    local env, why = TRIM.env(tr, true)
    if not env then return nil, "refused", name .. ": " .. (why or "could not make the Trim Volume envelope") end
    local new = math.max(-150, math.min(TRIM.MAX_DB, (cur or 0) + db))
    local mode = R.GetEnvelopeScalingMode(env)
    local val = R.ScaleToEnvelopeMode(mode, db_to_amp(new))
    if n == 1 then
      local _, t, _, shape, tension, sel = R.GetEnvelopePointEx(env, -1, 0)
      R.SetEnvelopePointEx(env, -1, 0, t, val, shape, tension, sel, true)
    else
      R.InsertEnvelopePointEx(env, -1, 0, val, 0, 0, false, true)
    end
    R.Envelope_SortPointsEx(env, -1)
    local back = TRIM.env_db(tr)
    if not back or math.abs(back - new) > 0.05 then
      return nil, "refused", name .. ": REAPER did not keep the trim envelope value (reads " .. tostring(back) .. " dB)"
    end
    return { track = name, via = "trim_env", now_db = round(back, 3) }
  end
  return nil, "bad_args", "unknown method " .. tostring(method)
end

-- READ: what each track's trim looks like now, plus the automation mode
function ops.trim_info(a)
  local trs, c, m = resolve_tracks(a.guids or {})
  if not trs then return err(c, m) end
  local out = {}
  for i, tr in ipairs(trs) do
    local e, n = TRIM.env_db(tr)
    local env = B2.vol_envelope(tr)
    out[i] = { guid = a.guids[i], name = track_name_of(tr), automode = math.floor(R.GetMediaTrackInfo_Value(tr, "I_AUTOMODE")),
               fader_db = round(amp_to_db(R.GetMediaTrackInfo_Value(tr, "D_VOL")), 3),
               trim_env_db = e and round(e, 3), trim_env_points = n, vol_env = env ~= nil }
  end
  return { tracks = out }
end

-- WRITE: tracks [{guid, db}], method trim_env | fader. One undo block (the handler's). All or nothing:
-- a refusal on any track is checked first on a dry pass for the envelope method, and the rest is rolled back by undo.
function ops.trim_tracks(a)
  if type(a.tracks) ~= "table" or #a.tracks == 0 then return err("bad_args", "trim_tracks: tracks must be a list") end
  local method = a.method or "trim_env"
  local guids = {}
  for _, e in ipairs(a.tracks) do
    if type(e.db) ~= "number" then return err("bad_args", "trim_tracks: db must be a number") end
    guids[#guids + 1] = e.guid
  end
  local trs, c, m = resolve_tracks(guids)
  if not trs then return err(c, m) end
  if method == "trim_env" then
    for _, tr in ipairs(trs) do
      local _, n = TRIM.env_db(tr)
      if n > 1 then return err("refused", track_name_of(tr) .. " has its own automation on the Trim Volume envelope (" .. n .. " points). I will not rewrite it.") end
    end
  end
  local out = {}
  for i, tr in ipairs(trs) do
    local r, c2, m2 = TRIM.apply(tr, a.tracks[i].db, method)
    if not r then return err(c2, m2) end
    out[#out + 1] = r
  end
  return { tracks = out, method = method }
end

-- READ: peak of a track since the last read, in dB (nil = silence). Used with the playing transport by the trim probe.
function ops.track_peak(a)
  local tr, c, m = one_track(a.guid)
  if not tr then return err(c, m) end
  local peak = 0
  for ch = 0, 1 do peak = math.max(peak, R.Track_GetPeakInfo(tr, ch)) end
  if a.clear then for ch = 0, 1 do R.Track_GetPeakHoldDB(tr, ch, true) end end
  return { peak_db = peak > 1e-9 and round(amp_to_db(peak), 3) or nil, play_state = R.GetPlayState() }
end

-- Probe helpers (smoke step 81). Both only touch the track they are given; the caller made it.
-- probe_prepare: silence it (no master send), put a tone generator on it, give it an active Volume envelope
-- that sits at -6 dB for a minute. Returns the tone plugin's index and what the plugin and the envelope read.
function ops.probe_prepare(a)
  local tr, c, m = one_track(a.guid)
  if not tr then return err(c, m) end
  R.SetMediaTrackInfo_Value(tr, "B_MAINSEND", 0)
  local i = R.TrackFX_AddByName(tr, "JS: Tone Generator", false, -1)
  if i < 0 then i = R.TrackFX_AddByName(tr, "Tone Generator", false, -1) end
  if i < 0 then return err("not_found", "JS: Tone Generator is not installed") end
  local out = { fx_index = i, params = {} }
  for p = 0, R.TrackFX_GetNumParams(tr, i) - 1 do
    local _, d = R.TrackFX_GetFormattedParamValue(tr, i, p, "")
    out.params[#out.params + 1] = param_name(tr, i, p) .. " = " .. tostring(d)
  end
  if a.vol_env then
    local env = B2.vol_envelope(tr)
    if not env then
      local id = find_action("vol_env_toggle")
      R.SetOnlyTrackSelected(tr)
      if id then R.Main_OnCommand(id, 0) end
      env = R.GetTrackEnvelopeByName(tr, "Volume")
    end
    if not env then return err("refused", "could not make a Volume envelope on the probe track") end
    R.GetSetEnvelopeInfo_String(env, "ACTIVE", "1", true)
    local mode = R.GetEnvelopeScalingMode(env)
    local v = R.ScaleToEnvelopeMode(mode, 0.5)
    for k, t in ipairs({ 0, 30, 60 }) do R.InsertEnvelopePointEx(env, -1, t, v, 0, 0, false, true) end
    R.Envelope_SortPointsEx(env, -1)
    out.env_points = R.CountEnvelopePointsEx(env, -1)
  end
  return out
end

-- track_prop: the few track settings a probe needs, nothing else.
function ops.track_prop(a)
  local tr, c, m = one_track(a.guid)
  if not tr then return err(c, m) end
  local ok = { I_AUTOMODE = true, B_MAINSEND = true, D_VOL = true }
  for k, v in pairs(a.props or {}) do
    if not ok[k] then return err("bad_args", "track_prop: " .. tostring(k) .. " is not allowed") end
    R.SetMediaTrackInfo_Value(tr, k, v)
  end
  return { automode = math.floor(R.GetMediaTrackInfo_Value(tr, "I_AUTOMODE")), vol = R.GetMediaTrackInfo_Value(tr, "D_VOL") }
end

M.ops = ops

------------------------------------------------------------------------------------------
-- request handling
------------------------------------------------------------------------------------------
local NO_UNDO_BLOCK = { undo = true, redo = true }
-- probe_fader runs INSIDE an undo block on purpose: it runs an action on a scratch track, and without a block that action
-- leaves its own undo point; undoing a later step then brings the deleted scratch track back (seen live 2026-12-17).
local NO_UNDO_OPS = { render_set = true, render_run = true }   -- project settings and files

local function required_ok(op, args)
  local REQ = {
    file_exists = { "kind", "name" }, get_fx_params = { "guid", "fx_index" }, transport = { "action" },
    set_track_state = { "guids", "state" }, set_track_volume = { "tracks" }, set_track_pan = { "tracks" },
    select_tracks = { "guids" }, marker = { "action" }, edit_action = { "action" }, add_fx = { "guid", "fx" },
    add_eq_band = { "guid", "band_type" }, set_fx_param = { "guid", "fx_index", "param", "value" },
    record_arm = { "guids", "armed" }, record_control = { "action" }, delete_last_recording = { "redo" },
    set_metronome = { "on" }, save_template = { "name" }, save_as = { "path" },
    set_send = { "sources", "dest" }, fx_enable = { "guid", "fx_index" }, set_fx_mix = { "guid", "fx_index", "wet_percent" },
    rename_track = { "guid", "name" }, color_track = { "guids" }, clear_states = { "kind" },
    set_phase_width = { "guids" }, describe_track = { "guid" }, track_channels = { "guid" },
    setup_sidechain = { "trigger", "target" },
    apply_edits = { "edits" }, create_midi_item = { "guid", "pos", "len" }, read_notes = { "items" }, write_notes = { "edits" }, mic_baseline_set = { "data" },
    track_volume_mode = { "guids" }, shift_volume = { "tracks" }, stereo_fix = { "tracks" }, make_bus = { "sources", "name" },
    preset_info = { "guid", "fx_index" }, preset_scan = { "guid", "fx_index" }, preset_step = { "guid", "fx_index", "action" },
    fx_snapshot = { "guid", "fx_index" }, fx_io_info = { "guid", "fx_index" }, probe_prepare = { "guid" }, track_prop = { "guid", "props" }, trim_tracks = { "tracks" }, trim_info = { "guids" }, track_peak = { "guid" }, fx_restore = { "guid", "fx_index", "params" },
    copy_fx = { "target_project", "pairs" }, apply_organization = { "order" }, open_project_in_tab = { "path" },
  }
  for _, k in ipairs(REQ[op] or {}) do
    if args[k] == nil then return false, op .. ": missing " .. k end
  end
  return true
end

-- Run one decoded request. Returns the reply table.
function M.handle(req)
  local id = type(req) == "table" and req.id or nil
  local function fail(code, message) return { id = id, ok = false, error = { code = code, message = message } } end
  if type(req) ~= "table" or type(req.op) ~= "string" then return fail("bad_args", "request needs an op") end
  local fn = ops[req.op]
  if not fn then return fail("unknown_op", "unknown op '" .. req.op .. "'") end
  local args = req.args
  if args == nil then args = {} end
  if type(args) ~= "table" then return fail("bad_args", "args must be an object") end
  local ok_args, why = required_ok(req.op, args)
  if not ok_args then return fail("bad_args", why) end
  if type(req.require_project) == "table" and #req.require_project > 0 then      -- the caller's own guard, checked at the last moment
    local name = tostring(project_name(active_project())):lower()
    local good = false
    for _, pre in ipairs(req.require_project) do
      if name:sub(1, #pre) == tostring(pre):lower() then good = true end
    end
    if not good then
      log("refused " .. req.op .. ": active project is '" .. name .. "'")
      return fail("wrong_project", "Refused: the active REAPER project is '" .. name .. "', not one this run may touch. Nothing was changed.")
    end
  end

  local is_read = READ_OPS[req.op]
  local use_block = not is_read and not NO_UNDO_OPS[req.op] and not (req.op == "edit_action" and NO_UNDO_BLOCK[args.action])
  if use_block then R.Undo_BeginBlock2(0); R.PreventUIRefresh(1) end
  last_op = req.op .. " " .. tostring(id)
  log("begin " .. last_op)
  local ok, result, code, message = xpcall(fn, with_traceback, args)
  if use_block then
    pcall(R.PreventUIRefresh, -1)
    pcall(R.Undo_EndBlock2, 0, req.undo_label or ("Voice: " .. req.op), -1)
  end
  if not ok then
    log("ERROR in " .. last_op .. ": " .. tostring(result))
    return fail("refused", "bridge error in " .. req.op .. ": " .. tostring(result):match("^[^\n]*") .. " (see bridge.log)")
  end
  if result == nil then log("failed " .. last_op .. ": " .. tostring(code) .. " " .. tostring(message)) end
  if result == nil then return fail(code or "refused", message or "failed") end
  return { id = id, ok = true, result = result }
end

------------------------------------------------------------------------------------------
-- spool loop
------------------------------------------------------------------------------------------
local done_ids, done_order = {}, {}

local function remember(id)
  done_ids[id] = true
  done_order[#done_order + 1] = id
  if #done_order > 500 then done_ids[table.remove(done_order, 1)] = nil end
end

local function write_state()
  local ok, state = pcall(build_state)
  if not ok then state = { error = tostring(state) } end
  write_atomic(S.dir .. "/state.json", json.encode({ ts = os.time(), state = state }))
end


local function list_inbox()
  R.EnumerateFiles(S.inbox, -1)                  -- -1 forces a directory re-read
  local names, i = {}, 0
  while true do
    local f = R.EnumerateFiles(S.inbox, i)
    if not f then break end
    if f:match("%.json$") then names[#names + 1] = f end
    i = i + 1
  end
  table.sort(names)
  return names
end

-- Write a reply file; never raises. Falls back to a plain error reply if encoding fails.
local function write_reply(rid, reply)
  local ok, text = pcall(json.encode, reply)
  if not ok then
    log("reply for " .. tostring(rid) .. " not encodable: " .. tostring(text))
    text = json.encode({ id = rid, ok = false, error = { code = "refused", message = "bridge could not encode the reply (see bridge.log)" } })
  end
  write_atomic(S.outbox .. "/" .. rid .. ".json", text)
end

-- Process one request file. Returns true if it was a write that changed state.
-- Whatever goes wrong inside, the caller gets an error reply in out/ (never silence).
local function process_file_unsafe(name, fid)
  local path = S.inbox .. "/" .. name
  local text = read_file(path)
  os.remove(path)                                -- at most once: remove before running
  if not text then return false end
  local ok, req = pcall(json.decode, text)
  local reply
  if not ok or type(req) ~= "table" then
    reply = { id = fid, ok = false, error = { code = "bad_args", message = "request is not valid JSON" } }
  elseif req.id and done_ids[req.id] then
    return false                                 -- duplicate delivery
  elseif type(req.ts) == "number" and os.time() - req.ts > STALE_REQUEST_S then
    reply = { id = req.id, ok = false, error = { code = "timeout", message = "request was stale, not run" } }
  else
    fid = req.id or fid
    reply = M.handle(req)
    if req.id then remember(req.id) end
  end
  local changed = type(req) == "table" and type(req.op) == "string" and not READ_OPS[req.op]
  if changed then
    local sok, serr = pcall(write_state)         -- fresh state before the reply is visible
    if not sok then log("write_state failed after " .. last_op .. ": " .. tostring(serr)) end
  end
  write_reply(reply.id or fid, reply)
  return changed
end

local function process_file(name)
  local fid = name:match("^[^%-]*%-(.+)%.json$") or name:gsub("%.json$", "")
  local ok, res = xpcall(process_file_unsafe, with_traceback, name, fid)
  if ok then return res end
  log("ERROR processing " .. name .. ": " .. tostring(res))
  write_reply(fid, { id = fid, ok = false,
                     error = { code = "refused", message = "bridge error: " .. tostring(res):match("^[^\n]*") .. " (see bridge.log)" } })
  return false
end

local clock = { hb = -1e9, state = -1e9, last_ps = -1 }

function M.step()
  local now = R.time_precise()
  local ps = R.GetPlayState()
  local dirty = ps ~= clock.last_ps
  clock.last_ps = ps
  local processed = 0
  for _, name in ipairs(list_inbox()) do
    process_file(name)
    processed = processed + 1
    if processed >= MAX_PER_TICK then break end
  end
  if B3C.job and B3C.job.state == "queued" and processed == 0 then B3C.run_job(); processed = 1 end   -- after the "started" answer is written
  if processed > 0 then clock.state = now end
  if dirty and processed == 0 or now - clock.state >= STATE_EVERY then
    write_state(); clock.state = now
  end
  if now - clock.hb >= HEARTBEAT_EVERY then
    write_heartbeat(); clock.hb = now
  end
end

local token = nil

local function loop()
  if R.GetExtState("reaper_voice", "bridge_token") ~= token then return end   -- superseded
  local ok, e = xpcall(M.step, with_traceback)
  if not ok then
    log("ERROR in loop: " .. tostring(e))
    R.ShowConsoleMsg("!SHOW:reaper_voice_bridge error (kept running): " .. tostring(e) .. "\n")
  end
  R.defer(loop)
end

function M.start(dir)
  init_spool(dir)
  token = tostring(R.time_precise()) .. ":" .. tostring(math.random(1, 1000000000))
  R.SetExtState("reaper_voice", "bridge_token", token, false)
  -- flag 1 alone made a second launch silently TERMINATE the bridge (the step-6 failure: the
  -- offline hint said "run the script", which switched it off). 1|2 = a second launch restarts it.
  if R.set_action_options then R.set_action_options(1 | 2) end
  log("start " .. VERSION .. " token " .. token)
  R.atexit(function()
    local mine = R.GetExtState("reaper_voice", "bridge_token") == token
    log("exit (" .. (mine and "stopped" or "superseded by a newer instance") .. "). Last op: " .. last_op)
    if mine then os.remove(S.dir .. "/heartbeat") end
  end)
  R.ShowConsoleMsg("!SHOW:reaper_voice_bridge " .. VERSION .. " running. Spool: " .. S.dir .. "\n")
  loop()
end

-- Managed mode (reaper_voice_bridge.lua, the loader, runs this file): the loader owns the defer loop, the token and
-- the exit hook, and can swap this file for a newer one while REAPER runs. It calls init, then step on every tick,
-- then stop. host = {loader = <loader version>, reloads = <n>} is shown in state.json under bridge.loader.
function M.init(host, dir)
  M.host = host
  init_spool(dir)
  log("start " .. VERSION .. " (loader " .. tostring(host and host.loader) .. ", load " .. tostring(host and host.reloads) .. ")")
end

function M.stop(reason, remove_heartbeat)
  log("exit (" .. tostring(reason) .. "). Last op: " .. last_op)
  if remove_heartbeat then os.remove(S.dir .. "/heartbeat") end
end

M.log = function(msg) if S.dir then log(msg) end end
M.VERSION = VERSION
M._internal = { build_state = build_state, init_spool = init_spool, write_state = write_state,
                process_file = process_file, list_inbox = list_inbox, find_action = find_action,
                fxchain_block = fxchain_block, replace_fxchain = replace_fxchain,
                parse_display = parse_display, clean_fx_name = clean_fx_name, parse_position = parse_position,
                update_recording = update_recording }

if rawget(_G, "REAPER_VOICE_TEST") or rawget(_G, "REAPER_VOICE_MANAGED") then return M end
M.start()
