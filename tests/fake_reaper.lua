-- A small in-memory stand-in for REAPER's ReaScript API, used to run reaper_voice_bridge.lua
-- under a plain Lua interpreter (lupa) in tests. It implements only the calls the bridge uses
-- and follows the signatures in reaper_side/API_CALLS.md. It is NOT proof the real REAPER
-- behaves the same: see PHASE4A_DONE.md "known unverified calls".
--
-- Globals expected from Python: __listdir(path) -> table of file names, __mkdir(path),
-- __resource_path (string).

local F = {}
local guid_n = 0
local function new_guid(prefix)
  guid_n = guid_n + 1
  return string.format("{%s-%04d}", prefix or "G", guid_n)
end

-- ReaEQ as the real one behaves (ReaScript docs + Cockos forum t=236196): no Type/Enabled params.
-- Three params per band (freq, gain, Q) then two more; type and enabled live in named config
-- values BANDTYPEn / BANDENABLEDn. Setting BANDENABLEDn works but returns false (reaper-sdk#14).
local BAND_LABELS = { "Low Shelf", "Band 2", "Band 3", "High Shelf" }

local function reaeq_band_params(label)
  return {
    { name = "Freq-" .. label, norm = 0.5, kind = "log", lo = 20, hi = 24000 },
    { name = "Gain-" .. label, norm = 0.5, kind = "lin", lo = -24, hi = 24 },
    { name = "Q-" .. label, norm = 0.5, kind = "lin", lo = 0.1, hi = 10 },
  }
end

local function reaeq_new(opts)
  local ps, bands = {}, {}
  local types = { 0, 2, 2, 1 }
  for n = 1, 4 do
    for _, p in ipairs(reaeq_band_params(BAND_LABELS[n])) do ps[#ps + 1] = p end
    bands[n] = { type = types[n], enabled = n <= 4 - (opts.reaeq_free_bands or 0) }
  end
  ps[#ps + 1] = { name = "Output gain", norm = 0.5, kind = "lin", lo = -24, hi = 24 }
  ps[#ps + 1] = { name = "Auto-gain", norm = 0.0, kind = "lin", lo = 0, hi = 1 }
  return ps, bands
end

local function display(p, norm)
  if p.kind == "list" then
    return p.options[math.min(#p.options - 1, math.floor(norm * #p.options)) + 1]
  end
  if p.kind == "toggle" then return norm >= 0.5 and "On" or "Off" end
  if p.kind == "enum" then
    local i = math.min(#EQ_TYPES - 1, math.floor(norm * #EQ_TYPES))
    return EQ_TYPES[i + 1]
  end
  if p.kind == "log" then return string.format("%.1f", p.lo * (p.hi / p.lo) ^ norm) end
  if p.kind == "lin" then return string.format("%.2f", p.lo + (p.hi - p.lo) * norm) end
  if p.kind == "db" then
    if norm <= 0 then return "-inf" end
    return string.format("%.2f", 20 * math.log(norm * 2, 10))
  end
  return string.format("%.3f", norm)
end

function F.new(opts)
  opts = opts or {}
  local R = { calls = {}, undo = {}, console = {}, ext = {}, deferred = {} }
  local actions = {                    -- id -> name ; names are test data, not claims about REAPER
    [41000] = "Transport: Play", [40668] = "Transport: Stop (DELETE all recorded media)", [40667] = "Transport: Stop (SAVE all recorded media)",
    [40364] = "Options: Toggle metronome", [40859] = "File: New project tab", [40078] = "View: Toggle mixer visible",
    [40252] = "Record: Set record mode to normal", [40076] = "Record: Set record mode to time selection auto-punch",
    [40253] = "Record: Set record mode to selected item auto-punch", [41819] = "Pre-roll: Toggle pre-roll on record",
    [53520] = "SWS/AW: Enable count-in before recording", [53521] = "SWS/AW: Disable count-in before recording",
    [43152] = "Options: New recording adds lanes (new lanes play exclusively)", [43153] = "Options: New recording adds media items in layers",
    [43151] = "Options: New recording does not add lanes",
    [41223] = "Track: Freeze to stereo",
    [40901] = "Track: Freeze to mono",
    [41644] = "Track: Unfreeze tracks (restore previously saved items and FX)", [40209] = "Item: Apply track/take FX to items",
    [40125] = "Take: Switch items to next take", [40126] = "Take: Switch items to previous take",
    [40129] = "Take: Delete active take from items", [40131] = "Take: Crop to active take in items",
    [42230] = "File: Render project, using the most recent render settings, auto-close render dialog",
    [40406] = "Track: Toggle track volume envelope visible", [40407] = "Track: Toggle track trim envelope visible",
  }
  if opts.no_actions then actions = {} end
  local toggles = { [40364] = 0, [40078] = 0, [40252] = 1, [40076] = 0, [40253] = 0, [41819] = 0 }
  local order = {}
  for id in pairs(actions) do order[#order + 1] = id end
  table.sort(order)

  local function new_project(path)
    return { path = path or "", tracks = {}, markers = {}, cursor = 0.0, play = 0, rep = 0, items = {}, saved = {},
             name = path and path:match("([^/]+)$") or "" }
  end
  local projects = { new_project(opts.path or "/Projects/Song/Song.RPP") }
  local active = 1
  R.projects = projects

  local function P(proj)
    if proj == 0 or proj == nil then return projects[active] end
    return proj
  end

  function R.add_track(name, depth, proj)
    local pr = proj or projects[active]
    local tr = { guid = new_guid("T"), props = { P_NAME = name, D_VOL = 1.0, D_PAN = 0.0, B_MUTE = 0, I_SOLO = 0,
                 I_RECARM = 0, I_SELECTED = 0, I_FOLDERDEPTH = depth or 0, I_CUSTOMCOLOR = 0, I_RECMON = 0 },
                 fx = {}, items = {}, proj = pr }
    pr.tracks[#pr.tracks + 1] = tr
    return tr
  end

  function R.add_open_project(path)
    projects[#projects + 1] = new_project(path)
    return projects[#projects]
  end

  function R.add_fx_direct(tr, name, params)
    tr.fx[#tr.fx + 1] = { name = name, params = params or {} }
  end

  local function track_index(tr)
    for i, t in ipairs(tr.proj.tracks) do if t == tr then return i end end
  end

  -- core ------------------------------------------------------------------------------------
  function R.GetResourcePath() return __resource_path end
  function R.GetAppVersion() return "7.00/fake" end
  function R.time_precise() return os.clock() end
  function R.defer(f) R.deferred[#R.deferred + 1] = f end
  function R.atexit(f) R.atexit_fn = f end
  function R.set_action_options(f) R.action_options = f end
  function R.ShowConsoleMsg(m) R.console[#R.console + 1] = m end
  function R.SetExtState(sec, k, v) R.ext[sec .. "/" .. k] = v end
  function R.GetExtState(sec, k) return R.ext[sec .. "/" .. k] or "" end
  function R.RecursiveCreateDirectory(p) __mkdir(p); return 1 end
  function R.file_exists(p)
    for _, pr in ipairs(projects) do if pr.path ~= "" and pr.path == p then return true end end   -- loaded project files exist
    local f = io.open(p, "rb"); if f then f:close(); return true end return false
  end
  function R.EnumerateFiles(dir, i)
    if i < 0 then return nil end
    local list = __listdir(dir)
    return list[i + 1]
  end
  function R.ColorToNative(r, g, b) return (b << 16) | (g << 8) | r end     -- BGR like Windows/mac native
  function R.ColorFromNative(c) return c & 255, (c >> 8) & 255, (c >> 16) & 255 end

  -- undo ------------------------------------------------------------------------------------
  R.undo_labels = {}
  function R.Undo_BeginBlock2(p) R.undo[#R.undo + 1] = { "begin" } end
  function R.Undo_EndBlock2(p, label, flags) R.undo[#R.undo + 1] = { "end", label, flags }; R.undo_labels[#R.undo_labels + 1] = label end
  function R.Undo_CanUndo2(p) return R.undo_labels[#R.undo_labels] end
  function R.Undo_DoUndo2(p) R.undone = (R.undone or 0) + 1; R.undo_labels[#R.undo_labels] = nil; return opts.nothing_to_undo and 0 or 1 end
  function R.Undo_DoRedo2(p) R.redone = (R.redone or 0) + 1; return 1 end
  function R.PreventUIRefresh(n) R.ui_prevent = (R.ui_prevent or 0) + n end
  function R.UpdateArrange() end
  function R.TrackList_AdjustWindows() end

  -- projects ---------------------------------------------------------------------------------
  function R.IsProjectDirty(proj) return opts.dirty and 1 or 0 end
  function R.EnumProjects(i)
    if i == -1 then return projects[active], projects[active].path end
    local p = projects[i + 1]
    if not p then return nil end
    return p, p.path
  end
  function R.GetProjectName(proj) return P(proj).name end
  function R.CountTracks(proj) return #P(proj).tracks end
  function R.GetTrack(proj, i) return P(proj).tracks[i + 1] end
  function R.GetTrackGUID(tr) return tr.guid end
  function R.GetMediaTrackInfo_Value(tr, k)
    if k == "IP_TRACKNUMBER" then return track_index(tr) end
    local d = { I_NCHAN = 2, D_WIDTH = 1.0, D_PANLAW = -1.0 }
    if tr.props[k] == nil and d[k] then return d[k] end
    return tr.props[k] or 0
  end
  function R.SetMediaTrackInfo_Value(tr, k, v) tr.props[k] = v; return true end
  function R.GetSetMediaTrackInfo_String(tr, k, s, set)
    if set then tr.props[k] = s; return true, s end
    return true, tr.props[k] or ""
  end
  function R.SetTrackSelected(tr, sel) tr.props.I_SELECTED = sel and 1 or 0 end
  function R.InsertTrackAtIndex(i, defaults)
    local pr = projects[active]
    local tr = { guid = new_guid("T"), props = { P_NAME = "", D_VOL = 1.0, D_PAN = 0.0, B_MUTE = 0, I_SOLO = 0,
                 I_RECARM = 0, I_SELECTED = 0, I_FOLDERDEPTH = 0, I_CUSTOMCOLOR = 0 }, fx = {}, items = {}, proj = pr }
    table.insert(pr.tracks, i + 1, tr)
  end
  function R.ReorderSelectedTracks(before, flag)
    local pr = projects[active]
    local sel, rest = {}, {}
    for _, t in ipairs(pr.tracks) do if t.props.I_SELECTED == 1 then sel[#sel + 1] = t else rest[#rest + 1] = t end end
    if #sel == 0 then return false end
    local out, placed = {}, false
    for i, t in ipairs(pr.tracks) do
      if i - 1 == before and not placed then for _, s in ipairs(sel) do out[#out + 1] = s end; placed = true end
      if t.props.I_SELECTED ~= 1 then out[#out + 1] = t end
    end
    if not placed then for _, s in ipairs(sel) do out[#out + 1] = s end end
    pr.tracks = out
    return true
  end
  function R.GetProjectLength(proj) return 100.0 end
  function R.GetCursorPosition() return projects[active].cursor end
  function R.SetEditCurPos(pos) projects[active].cursor = pos end
  function R.GetSetRepeat(v)
    local p = projects[active]
    if v == -1 then return p.rep end
    if v > 1 then p.rep = 1 - p.rep else p.rep = v end
    return p.rep
  end

  -- transport ---------------------------------------------------------------------------------
  function R.GetPlayState() return projects[active].play end
  function R.GetPlayPosition() return projects[active].cursor end
  function R.CSurf_OnPlay() projects[active].play = 1 end
  function R.CSurf_OnPause() projects[active].play = projects[active].play | 2 end
  function R.CSurf_OnStop()
    local p = projects[active]
    -- opts.prompt_on_stop: real REAPER shows a modal "save or delete" prompt that freezes the script
    if opts.prompt_on_stop and (p.play & 4) ~= 0 then error("MODAL PROMPT: CSurf_OnStop while recording") end
    p.play = 0
  end
  function R.CSurf_OnRecord()
    local p = projects[active]
    p.play = 5
    p.rec_start = p.cursor
    for _, tr in ipairs(p.tracks) do
      if tr.props.I_RECARM > 0 then
        local it = { guid = new_guid("I"), pos = p.cursor, len = 5.0, track = tr, selected = false }
        tr.items[#tr.items + 1] = it
        p.items[#p.items + 1] = it
      end
    end
  end
  function R.Main_OnCommand(id, flag)
    R.calls[#R.calls + 1] = { "Main_OnCommand", id }
    local p = projects[active]
    if id == 40667 then
      p.play = 0
    elseif id == 40668 then
      p.play = 0
      for _, tr in ipairs(p.tracks) do
        for i = #tr.items, 1, -1 do if tr.items[i].pos >= (p.rec_start or 0) then table.remove(tr.items, i) end end
      end
      p.items = {}
    elseif id == 40364 or id == 40078 or id == 41819 then toggles[id] = 1 - toggles[id]
    elseif id == 40252 or id == 40076 or id == 40253 then toggles[40252], toggles[40076], toggles[40253] = 0, 0, 0; toggles[id] = 1
    elseif id == 41223 or id == 40901 or id == 41644 or id == 40209 then
      R.freeze_calls = R.freeze_calls or {}
      local sel = {}
      for _, t in ipairs(p.tracks) do if t.props.I_SELECTED == 1 then sel[#sel + 1] = t.props.P_NAME end end
      R.freeze_calls[#R.freeze_calls + 1] = { id, table.concat(sel, ",") }
    elseif id == 40125 or id == 40126 or id == 40129 or id == 40131 then R.take_calls = (R.take_calls or 0) + 1
    elseif id == 40859 then
      projects[#projects + 1] = new_project("")
      active = #projects
    end
  end
  function R.SectionFromUniqueID(id) return { section = id } end
  function R.kbd_enumerateActions(sec, i)
    local id = order[i + 1]
    if not id then return 0, "" end
    return id, actions[id]
  end
  function R.kbd_getTextFromCmd(id, sec) return actions[id] or "" end
  function R.GetToggleCommandState(id) return toggles[id] or -1 end

  -- items --------------------------------------------------------------------------------------
  function R.CountTrackMediaItems(tr) return #tr.items end
  function R.GetTrackMediaItem(tr, i) return tr.items[i + 1] end
  local ITEM_DEFAULT = { D_VOL = 1.0 }
  function R.GetMediaItemInfo_Value(it, k)
    if k == "D_POSITION" then return it.pos elseif k == "D_LENGTH" then return it.len end
    local p = it.props or {}
    if p[k] ~= nil then return p[k] end
    return ITEM_DEFAULT[k] or 0
  end
  function R.SetMediaItemInfo_Value(it, k, v)
    if k == "D_POSITION" then it.pos = v elseif k == "D_LENGTH" then it.len = v
    else it.props = it.props or {}; it.props[k] = v end
    return true
  end
  function R.GetSetMediaItemInfo_String(it, k, s, set) return true, it.guid end
  function R.DeleteTrackMediaItem(tr, it)
    for i, x in ipairs(tr.items) do if x == it then table.remove(tr.items, i); R.deleted_items = (R.deleted_items or 0) + 1; return true end end
    return false
  end
  function R.CountMediaItems(proj)
    local n = 0
    for _, t in ipairs(P(proj).tracks) do n = n + #t.items end
    return n
  end
  function R.GetMediaItem(proj, i)
    local all = {}
    for _, t in ipairs(P(proj).tracks) do for _, it in ipairs(t.items) do all[#all + 1] = it end end
    return all[i + 1]
  end
  function R.GetMediaItemTrack(it) return it.track end
  function R.SplitMediaItem(it, pos)
    R.splits = (R.splits or 0) + 1
    if not it.take then return it end                                  -- old tests: items without a take only count
    if pos <= it.pos or pos >= it.pos + it.len then return nil end
    local right = { guid = new_guid("I"), pos = pos, len = it.pos + it.len - pos, track = it.track, selected = false,
                    props = {}, take = { props = {}, src = it.take.src } }
    for k, v in pairs(it.props or {}) do right.props[k] = v end
    for k, v in pairs(it.take.props) do right.take.props[k] = v end
    right.take.props.D_STARTOFFS = (it.take.props.D_STARTOFFS or 0) + (pos - it.pos) * (it.take.props.D_PLAYRATE or 1)
    right.props.D_FADEINLEN = 0
    it.props = it.props or {}
    it.props.D_FADEOUTLEN = 0
    it.len = pos - it.pos
    local tr = it.track
    for i, x in ipairs(tr.items) do if x == it then table.insert(tr.items, i + 1, right); break end end
    tr.proj.items[#tr.proj.items + 1] = right
    return right
  end
  local TAKE_DEFAULT = { D_PLAYRATE = 1.0, D_VOL = 1.0, D_STARTOFFS = 0.0 }
  function R.GetMediaItemTakeInfo_Value(take, k)
    if take.props[k] ~= nil then return take.props[k] end
    return TAKE_DEFAULT[k] or 0
  end
  function R.GetSetMediaItemTakeInfo_String(take, k, s, set)
    take.guid = take.guid or new_guid("K")
    return true, take.guid
  end
  function R.GetMediaSourceFileName(src) return src.file or "" end
  function R.GetMediaSourceType(src) return src.type or "WAVE" end
  function R.GetMediaSourceSampleRate(src) return src.sr or 48000 end
  function R.GetTakeNumStretchMarkers(take) return take.stretch or 0 end
  function R.TakeFX_GetCount(take) return take.fx or 0 end
  function R.PCM_Source_GetSectionInfo(src) return src.section or false, 0.0, 0.0, src.reversed or false end

  -- markers ------------------------------------------------------------------------------------
  function R.AddProjectMarker2(proj, isrgn, pos, rgnend, name, want, color)
    local p = P(proj)
    p.next_marker = (p.next_marker or 0) + 1
    p.markers[#p.markers + 1] = { pos = pos, name = name, idx = p.next_marker, isrgn = isrgn and true or false, rgnend = rgnend }
    return p.next_marker
  end
  function R.EnumProjectMarkers3(proj, i)
    local m = P(proj).markers[i + 1]
    if not m then return 0 end
    return i + 1, m.isrgn or false, m.pos, m.rgnend or 0, m.name, m.idx, 0
  end
  function R.DeleteProjectMarker(proj, idx, isrgn)
    local p = P(proj)
    for i, m in ipairs(p.markers) do if m.idx == idx then table.remove(p.markers, i); return true end end
    return false
  end
  function R.SetProjectMarker3(proj, idx, isrgn, pos, rgnend, name, color)
    for _, m in ipairs(P(proj).markers) do if m.idx == idx then m.pos, m.name = pos, name; return true end end
    return false
  end

  -- FX ---------------------------------------------------------------------------------------
  local INSTALLED = { { "VST: ReaEQ (Cockos)", "reaeq" }, { "VST: ReaComp (Cockos)", "reacomp" },
                      { "VST3: Fancy EQ (Vendor)", "fancy" }, { "VST3: C6-SideChain Stereo (Waves)", "c6" }, { "VST3: C6-SideChain Mono (Waves)", "c6m" }, { "JS: Volume Adjustment", "js" } }
  if opts.many_fx then
    for k = 1, opts.many_fx do INSTALLED[#INSTALLED + 1] = { "VST3: Plugin " .. k .. " (Vendor)", "p" .. k } end
  end
  function R.EnumInstalledFX(i)
    local e = INSTALLED[i + 1]
    if not e then return false end
    return true, e[1], e[2]
  end
  function R.TrackFX_GetCount(tr) return #tr.fx end
  function R.TrackFX_GetFXName(tr, i)
    local f = tr.fx[i + 1]
    if not f then return false, "" end
    return true, "VST: " .. f.name .. " (Cockos)"
  end
  function R.TrackFX_AddByName(tr, name, rec, inst)
    local known = false
    for _, e in ipairs(INSTALLED) do if e[1]:lower():find(name:lower(), 1, true) then known = true end end
    if not known then return -1 end
    local fx
    local full = name
    name = name:gsub("^%w+:%s*", ""):gsub("%s*%b()%s*$", "")
    if opts.add_fails and name == opts.add_fails then return -1 end
    if name == "ReaComp" then
      fx = { name = name, params = {
        { name = "Thresh", norm = 0.5, kind = "lin", lo = -60, hi = 0 },
        { name = "Ratio", norm = 0.1, kind = "lin", lo = 1, hi = 100 },
        { name = "Attack", norm = 0.1, kind = "lin", lo = 0, hi = 500 },
        { name = "Release", norm = 0.1, kind = "lin", lo = 0, hi = 5000 },
        { name = opts.reacomp_detector_name or "Detector input", norm = 0.0, kind = "list",
          options = opts.reacomp_options or { "Main Input", "Auxiliary Input L+R", "Main L, Aux R" } },
        { name = "Wet", norm = 1.0, kind = "lin", lo = 0, hi = 1 } } }
      if opts.reacomp_no_detector or opts.reacomp_live then table.remove(fx.params, 5) end
      if opts.reacomp_live then                              -- as REAPER 7.58 lists it: a numeric SignIn, no menu
        table.insert(fx.params, 5, { name = "SignIn", norm = 0.0, kind = "lin", lo = 0, hi = 1084 })
      end
    elseif name == "ReaEQ" then
      local params, bands = reaeq_new(opts)
      fx = { name = name, params = params, bands = bands }
    elseif name == "Volume Adjustment" then
      fx = { name = name, params = { { name = "Volume", norm = 150 / 162, kind = "lin", lo = -150, hi = 12 } } }
    elseif name:find("SideChain", 1, true) then            -- a Waves-style sidechain variant: key pins, a switch, a listen button
      fx = { name = name, inpins = name:find("Mono", 1, true) and 2 or 4, outpins = name:find("Mono", 1, true) and 1 or 2, params = {
        { name = "Threshold", norm = 0.5, kind = "lin", lo = -60, hi = 0 },
        { name = "Ratio", norm = 0.1, kind = "lin", lo = 1, hi = 100 },
        { name = "Side Chain Expert Mode", norm = 0.0, kind = "toggle" },
        { name = "SideChain Listen", norm = 0.0, kind = "toggle" },
        { name = "SideChain", norm = 0.0, kind = "list", options = { "Internal", "External" } } } }
    else
      fx = { name = name, params = { { name = "Thresh", norm = 0.5, kind = "lin", lo = -60, hi = 0 } } }
    end
    local pos = #tr.fx
    if inst <= -1000 then pos = math.min(#tr.fx, -1000 - inst) end
    R.fx_serial = (R.fx_serial or 0) + 1
    fx.guid = "{FX-" .. tostring(R.fx_serial) .. "}"
    if opts.autofloat then fx.float = true end             -- REAPER pref "Auto-float newly created FX windows"
    if opts.autochain then tr.chain_vis = pos end
    table.insert(tr.fx, pos + 1, fx)
    return pos
  end
  function R.TrackFX_Delete(tr, i) table.remove(tr.fx, i + 1); return true end
  function R.TrackFX_SetPreset(tr, i, name) R.preset = name; return true end
  function R.TrackFX_Show(tr, i, flag)
    R.shown = { i, flag }
    R.show_calls = R.show_calls or {}
    R.show_calls[#R.show_calls + 1] = { i, flag }
    local fx = tr.fx[i + 1]
    if flag == 0 then tr.chain_vis = nil elseif flag == 1 then tr.chain_vis = i
    elseif flag == 2 and fx then fx.float = nil elseif flag == 3 and fx then fx.float = true end
  end
  function R.TrackFX_GetFloatingWindow(tr, i) local fx = tr.fx[i + 1]; return fx and fx.float and "HWND" or nil end
  function R.TrackFX_GetChainVisible(tr) return tr.chain_vis or -1 end
  function R.TrackFX_GetFXGUID(tr, i) local fx = tr.fx[i + 1]; return fx and fx.guid end
  function R.TrackFX_GetNamedConfigParm(tr, i, name)
    local fx = tr.fx[i + 1]
    if name == "renamed_name" then return fx.renamed ~= nil, fx.renamed or "" end
    local kind, n = name:match("^(BAND%a+)(%d+)$")
    local band = fx.bands and kind and fx.bands[tonumber(n) + 1]
    if not band then return false, "" end
    if kind == "BANDTYPE" then return true, tostring(band.type) end
    if kind == "BANDENABLED" then return true, band.enabled and "1" or "0" end
    return false, ""
  end
  function R.TrackFX_SetNamedConfigParm(tr, i, name, value)
    local fx = tr.fx[i + 1]
    if name == "renamed_name" then fx.renamed = value; return true end
    local kind, n = name:match("^(BAND%a+)(%d+)$")
    if not (fx.bands and kind) then return false end
    n = tonumber(n)
    if n == #fx.bands and kind == "BANDENABLED" and opts.reaeq_can_add and value == "1" then
      fx.bands[n + 1] = { type = 2, enabled = true }
      local at = #fx.params - 2
      for k, p in ipairs(reaeq_band_params("Band " .. (n + 1))) do table.insert(fx.params, at + k, p) end
      return false
    end
    local band = fx.bands[n + 1]
    if not band then return false end
    if kind == "BANDTYPE" then band.type = tonumber(value); return true end
    if kind == "BANDENABLED" then band.enabled = value == "1"; return false end   -- works, returns false
    return false
  end
  function R.TrackFX_GetNumParams(tr, i) return #tr.fx[i + 1].params end
  function R.TrackFX_GetParamName(tr, i, p) return true, tr.fx[i + 1].params[p + 1].name end
  function R.TrackFX_GetParamNormalized(tr, i, p) return tr.fx[i + 1].params[p + 1].norm end
  function R.TrackFX_SetParamNormalized(tr, i, p, v)
    tr.fx[i + 1].params[p + 1].norm = math.max(0, math.min(1, v)); return true
  end
  function R.TrackFX_FormatParamValueNormalized(tr, i, p, v)
    if opts.no_cockos_format then return false, "" end
    return true, display(tr.fx[i + 1].params[p + 1], v)
  end
  function R.TrackFX_GetFormattedParamValue(tr, i, p)
    local pr = tr.fx[i + 1].params[p + 1]
    return true, display(pr, pr.norm)
  end

  -- batch 1 --------------------------------------------------------------------------------
  local function sends_of(tr) tr.sends = tr.sends or {}; return tr.sends end
  function R.CreateTrackSend(src, dst)
    local l = sends_of(src)
    if dst == nil then R.hw_sends = (R.hw_sends or 0) + 1 end
    l[#l + 1] = { dest = dst, D_VOL = 1.0, I_SENDMODE = 0, I_DSTCHAN = 0 }
    return #l - 1
  end
  function R.RemoveTrackSend(tr, cat, i) table.remove(sends_of(tr), i + 1); return true end
  function R.GetTrackNumSends(tr, cat)
    if cat == 0 then return #sends_of(tr) end
    local n = 0
    for _, t in ipairs(tr.proj.tracks) do for _, sd in ipairs(sends_of(t)) do if sd.dest == tr then n = n + 1 end end end
    return n
  end
  function R.GetTrackSendName(tr, i)
    local sd = sends_of(tr)[i + 1]
    if not sd then return false, "" end
    return true, sd.dest.props.P_NAME
  end
  function R.GetTrackSendInfo_Value(tr, cat, i, k)
    local sd = sends_of(tr)[i + 1]
    if k == "P_DESTTRACK" then return opts.send_dest_as_number and 12345 or sd.dest end
    return sd[k] or 0
  end
  function R.SetTrackSendInfo_Value(tr, cat, i, k, v) sends_of(tr)[i + 1][k] = v; return true end
  function R.TrackFX_GetEnabled(tr, i) return tr.fx[i + 1].enabled ~= false end
  function R.TrackFX_SetEnabled(tr, i, on) tr.fx[i + 1].enabled = on end
  function R.TrackFX_GetOffline(tr, i) return opts.offline == true end
  function R.GetSet_LoopTimeRange2(proj, set, isloop, s, e, seek)
    local p = P(proj)
    if set then p.loop_range = { s, e } end
    local r = p.loop_range or { 0, 0 }
    return r[1], r[2]
  end
  function R.GetSetRepeatEx(proj, v)
    local p = P(proj)
    if v == -1 then return p.rep end
    if v > 1 then p.rep = 1 - p.rep else p.rep = v end
    return p.rep
  end
  function R.parse_timestr_pos(str, mode)
    local bar, beat = str:match("^(%d+)%.(%d+)%.")
    if not bar then return 0 end
    return ((tonumber(bar) - 1) * 4 + (tonumber(beat) - 1)) * 0.5          -- 120 bpm, 4/4
  end
  function R.SetEditCurPos2(proj, t, moveview, seek) P(proj).cursor = t; R.seek_flag = seek end
  function R.TimeMap2_timeToBeats(proj, t)
    local full = t / 0.5
    local measures = math.floor(full / 4)
    return full - measures * 4, measures, 4, full, 4
  end
  function R.TimeMap2_beatsToTime(proj, b) return b * 0.5 end
  local tempo = { 4, 4, 120.0 }
  function R.TimeMap_GetTimeSigAtTime(proj, t) return tempo[1], tempo[2], tempo[3] end
  function R.Master_GetTempo() return tempo[3] end
  function R.SetCurrentBPM(proj, bpm, wantundo) tempo[3] = bpm end
  function R.SetTempoTimeSigMarker(proj, i, t, mp, bt, bpm, num, den, lin)
    R.tempo_marker = { t = t, bpm = bpm, num = num, den = den }
    tempo[1], tempo[2], tempo[3] = num or 4, den or 4, bpm
    return true
  end
  local master = { props = { D_VOL = 1.0, B_MUTE = 0 }, fx = {}, items = {} }
  function R.GetMasterTrack(proj) master.proj = P(proj); return master end
  function R.Track_GetPeakHoldDB(tr, ch, clear) return opts.master_peak or -30000 end
  function R.GetNumAudioOutputs() return opts.n_outputs or 8 end
  function R.GetOutputChannelName(i) return "Out " .. (i + 1) end
  function R.SelectProjectInstance(p) for i, q in ipairs(projects) do if q == p then active = i end end end
  function R.CountTakes(it) return it.takes or 1 end
  function R.SetMediaItemSelected(it, v) it.selected = v end
  function R.GetNumAudioInputs() return opts.n_inputs or 8 end
  function R.SetTrackAutomationMode(tr, m) tr.props.I_AUTOMODE = m end
  function R.SetGlobalAutomationOverride(m) R.global_auto = m end
  function R.SoloAllTracks(n) for _, t in ipairs(projects[active].tracks) do t.props.I_SOLO = n end; R.solo_all = n end
  function R.MuteAllTracks(m) for _, t in ipairs(projects[active].tracks) do t.props.B_MUTE = m and 1 or 0 end end
  function R.ClearAllRecArmed() for _, t in ipairs(projects[active].tracks) do t.props.I_RECARM = 0 end end
  function R.TrackFX_GetParamFromIdent(tr, i, id)
    if id ~= ":wet" then return -1 end
    for k, p in ipairs(tr.fx[i + 1].params) do if p.name == "Wet" then return k - 1 end end
    return -1
  end
  function R.GetTrackAutomationMode(tr) return tr.props.I_AUTOMODE or 0 end
  function R.GetInputChannelName(i) return "Input " .. (i + 1) end
  function R.GetAudioDeviceInfo(attr)
    if opts.no_device then return false, "" end
    if attr == "SRATE" then return true, tostring(opts.srate or 48000) end
    if attr == "BSIZE" then return true, "512" end
    if attr == "IDENT_OUT" then return true, opts.out_device or opts.device or "Fake Interface" end
    return true, opts.device or "Fake Interface"
  end
  function R.GetActiveTake(item) return item.take end
  function R.GetMediaItemTake_Source(take) return take.src end
  function R.GetMediaSourceNumChannels(src) return src.ch end
  function R.TrackFX_GetIOSize(tr, i) return 1, tr.fx[i + 1].inpins or 2, tr.fx[i + 1].outpins or 2 end
  function R.TrackFX_GetPinMappings(tr, i, isout, pin)
    local fx = tr.fx[i + 1]
    local v = fx.pins and fx.pins[(isout == 1 and "o" or "i") .. pin]
    if v == nil then v = 1 << pin end        -- REAPER default: pin n reads channel n+1
    return v, 0
  end
  function R.TrackFX_SetPinMappings(tr, i, isout, pin, lo, hi)
    local fx = tr.fx[i + 1]
    fx.pins = fx.pins or {}
    fx.pins[(isout == 1 and "o" or "i") .. pin] = lo
    return not opts.no_pins
  end
  function R.TrackFX_CopyToTrack(src, si, dst, di, move)
    if opts.no_cross_project_copy and src.proj ~= dst.proj then return end
    local f = src.fx[si + 1]
    local copy = { name = f.name, params = {}, bands = f.bands }
    for k, p in ipairs(f.params) do local c = {}; for a, b in pairs(p) do c[a] = b end; copy.params[k] = c end
    table.insert(dst.fx, math.min(di, #dst.fx) + 1, copy)
  end
  function R.GetLastTouchedFX()
    local lt = R.last_touched
    if not lt then return false, 0, 0, 0 end
    return true, track_index(lt.tr), lt.fx, lt.param
  end
  function R.SetProjExtState(proj, ext, key, val) P(proj).extstate = P(proj).extstate or {}; P(proj).extstate[ext .. "/" .. key] = val; return 0 end
  function R.GetProjExtState(proj, ext, key)
    local v = (P(proj).extstate or {})[ext .. "/" .. key]
    if v == nil then return 0, "" end
    return #v, v
  end
  -- minimal chunk support: FXCHAIN lines are stored as text
  function R.GetTrackStateChunk(tr, s, undo)
    local lines = { "<TRACK", "NAME x" }
    if #tr.fx > 0 then
      lines[#lines + 1] = "<FXCHAIN"
      for _, f in ipairs(tr.fx) do lines[#lines + 1] = "<VST \"" .. f.name .. "\""; lines[#lines + 1] = ">" end
      lines[#lines + 1] = ">"
    end
    lines[#lines + 1] = ">"
    return true, table.concat(lines, "\n") .. "\n"
  end
  function R.SetTrackStateChunk(tr, chunk, undo)
    tr.fx = {}
    for name in chunk:gmatch('<VST "([^"]+)"') do tr.fx[#tr.fx + 1] = { name = name, params = {} } end
    R.chunk_set = chunk
    return true
  end

  -- files --------------------------------------------------------------------------------------
  function R.Main_SaveProject(proj, force) R.saved_plain = true end
  function R.Main_SaveProjectEx(proj, path, options)
    R.calls[#R.calls + 1] = { "Main_SaveProjectEx", path, options }
    -- a path without a folder cannot be opened, so nothing is written (as in real REAPER)
    local f = io.open(path, "wb")
    if not f then return end
    f:write("<REAPER_PROJECT>"); f:close()
    if (options & 8) ~= 0 then projects[active].path = path; projects[active].name = path:match("([^/]+)$") end
  end
  function R.Main_openProject(name)
    R.opened = name
    local path = name:gsub("^noprompt:", "")
    projects[active].path = path
    projects[active].name = path:match("([^/]+)$")
  end

  -- batch 2 part 1 ---------------------------------------------------------------------------
  function R.DeleteTrack(tr)
    for i, t in ipairs(tr.proj.tracks) do if t == tr then table.remove(tr.proj.tracks, i); return end end
  end
  function R.SetOnlyTrackSelected(tr)
    for _, t in ipairs(tr.proj.tracks) do t.props.I_SELECTED = (t == tr) and 1 or 0 end
  end
  function R.SetMediaItemTakeInfo_Value(take, k, v) take.props[k] = v; return true end
  function R.get_config_var_string(name)
    if name == "panlaw" and opts.panlaw then return true, tostring(opts.panlaw) end
    return false, ""
  end
  function R.CountProjectMarkers(proj)
    local p = P(proj)
    local nr = 0
    for _, m in ipairs(p.markers) do if m.isrgn then nr = nr + 1 end end
    return #p.markers, #p.markers - nr, nr
  end

  function R.add_item(tr, ch)
    local it = { guid = new_guid("I"), pos = 0.0, len = 1.0, track = tr, selected = false, take = { props = {}, src = { ch = ch or 2 } } }
    tr.items[#tr.items + 1] = it
    tr.proj.items[#tr.proj.items + 1] = it
    return it
  end

  -- volume envelopes. Scaling mode 1 is a made-up non-linear curve (amp = v^2): it only proves that the bridge
  -- converts through ScaleFrom/ScaleToEnvelopeMode instead of treating values as amplitude.
  local function env_of(tr) tr.env = tr.env or {}; return tr.env end
  function R.add_volume_envelope(tr, pts, active, items)
    env_of(tr).Volume = { active = active ~= false, points = pts or {}, items = items or {}, mode = opts.env_scaling or 0 }
    return tr.env.Volume
  end
  function R.add_trim_envelope(tr, pts, active)
    env_of(tr)["Trim Volume"] = { active = active ~= false, points = pts or {}, items = {}, mode = opts.env_scaling or 0 }
    return tr.env["Trim Volume"]
  end
  function R.GetTrackEnvelopeByName(tr, name) return env_of(tr)[name] end
  function R.GetSetEnvelopeInfo_String(env, k, s, set)
    if k ~= "ACTIVE" then return false, "" end
    if set then env.active = (s == "1"); return true, s end
    return true, env.active and "1" or "0"
  end
  local function pts_of(env, ai) if ai < 0 then return env.points end return env.items[ai + 1].points end
  function R.CountAutomationItems(env) return #env.items end
  function R.CountEnvelopePointsEx(env, ai) return #pts_of(env, ai) end
  function R.GetEnvelopePointEx(env, ai, i)
    local p = pts_of(env, ai)[i + 1]
    if not p then return false end
    return true, p.t, p.v, p.shape or 0, p.tension or 0, p.sel or false
  end
  function R.SetEnvelopePointEx(env, ai, i, t, v, shape, tension, sel, nosort)
    local p = pts_of(env, ai)[i + 1]
    if not p then return false end
    p.t, p.v, p.shape, p.tension, p.sel = t, v, shape, tension, sel
    return true
  end
  function R.InsertEnvelopePointEx(env, ai, t, v, shape, tension, sel, nosort)
    local l = pts_of(env, ai)
    l[#l + 1] = { t = t, v = v, shape = shape, tension = tension, sel = sel }
    return true
  end
  function R.Envelope_SortPointsEx(env, ai)
    table.sort(pts_of(env, ai), function(a, b) return a.t < b.t end); R.sorted = (R.sorted or 0) + 1; return true
  end
  function R.GetEnvelopeScalingMode(env) return env.mode end
  function R.ScaleFromEnvelopeMode(mode, v) if mode == 1 then return v * v end return v end
  function R.ScaleToEnvelopeMode(mode, a) if mode == 1 then return math.sqrt(a) end return a end
  function R.Envelope_Evaluate(env, t, sr, n)
    local p = env.points[1]
    return 1, p and p.v or 1.0, 0, 0, 0
  end
  -- what the fader really does under an envelope: opts.fader_offset_modes lists the automation modes where D_VOL is a trim
  function R.GetTrackUIVolPan(tr)
    local env = tr.env and tr.env.Volume
    local d = tr.props.D_VOL
    if env and env.active then
      local mode = tr.props.I_AUTOMODE or 0
      local e = R.ScaleFromEnvelopeMode(env.mode, env.points[1] and env.points[1].v or 1)
      for _, m in ipairs(opts.fader_offset_modes or {}) do if m == mode then return true, d * e, tr.props.D_PAN end end
      return true, e, tr.props.D_PAN
    end
    return true, d, tr.props.D_PAN
  end

  -- presets and render settings
  function R.TrackFX_GetPresetIndex(tr, i)
    local f = tr.fx[i + 1]
    return f.preset_index or -1, #(f.presets or {})
  end
  function R.TrackFX_GetPreset(tr, i)
    local f = tr.fx[i + 1]
    local idx = f.preset_index or -1
    if idx < 0 or not f.presets then return false, "" end
    return true, f.presets[idx + 1]
  end
  function R.TrackFX_SetPresetByIndex(tr, i, idx)
    local f = tr.fx[i + 1]
    if not f.presets or idx < 0 or idx >= #f.presets then return false end
    f.preset_index = idx
    for k, v in ipairs((f.preset_values or {})[idx + 1] or {}) do f.params[k].norm = v end
    R.preset_sets = (R.preset_sets or 0) + 1
    return true
  end
  function R.TrackFX_NavigatePresets(tr, i, d)
    local f = tr.fx[i + 1]
    local n = #(f.presets or {})
    if n == 0 then return false end
    return R.TrackFX_SetPresetByIndex(tr, i, ((f.preset_index or -1) + d) % n)
  end
  local plain_set_preset = R.TrackFX_SetPreset
  function R.TrackFX_SetPreset(tr, i, name)
    local f = tr.fx[i + 1]
    if f.presets then
      for k, n in ipairs(f.presets) do if n == name then return R.TrackFX_SetPresetByIndex(tr, i, k - 1) end end
      return false
    end
    return plain_set_preset(tr, i, name)
  end
  local RENDER_DEFAULT = { RENDER_SETTINGS = 0, RENDER_BOUNDSFLAG = 1, RENDER_CHANNELS = 2, RENDER_SRATE = 0, RENDER_DITHER = 0,
                           RENDER_TAILFLAG = 0, RENDER_TAILMS = 0, RENDER_ADDTOPROJ = 0, RENDER_NORMALIZE = 0,
                           RENDER_NORMALIZE_TARGET = 1.0, RENDER_BRICKWALL = 1.0, RENDER_STARTPOS = 0, RENDER_ENDPOS = 0 }
  function R.GetSetProjectInfo(proj, k, v, set)
    local p = P(proj)
    p.info = p.info or {}
    if set then p.info[k] = v; return v end
    if p.info[k] ~= nil then return p.info[k] end
    return RENDER_DEFAULT[k] or 0
  end
  function R.GetSetProjectInfo_String(proj, k, s, set)
    local p = P(proj)
    p.sinfo = p.sinfo or { RENDER_FILE = "/Projects/Song/Renders", RENDER_PATTERN = "$project", RENDER_FORMAT = "evaw" }
    if set then p.sinfo[k] = s; return true, s end
    if k == "RENDER_TARGETS" then
      local name = (p.name or ""):gsub("%.[Rr][Pp][Pp]$", "")
      return true, p.sinfo.RENDER_FILE .. "/" .. p.sinfo.RENDER_PATTERN:gsub("%$project", name) .. ".wav"
    end
    if k == "RENDER_STATS_SUMMARY" then return true, "fake loudness -14.0 LUFS" end
    if k == "RENDER_STATS" then return true, "" end
    return true, p.sinfo[k] or ""
  end
  local base_on_command = R.Main_OnCommand
  function R.Main_OnCommand(id, flag)
    base_on_command(id, flag)
    if id == 42230 then R.rendered = (R.rendered or 0) + 1 end
    if id == 40407 then
      for _, t in ipairs(projects[active].tracks) do
        if t.props.I_SELECTED == 1 and not (t.env and t.env["Trim Volume"]) then
          R.add_trim_envelope(t, {}, false)
        end
      end
    end
    if id == 40406 then
      for _, t in ipairs(projects[active].tracks) do
        if t.props.I_SELECTED == 1 and not (t.env and t.env.Volume) and not opts.no_env_toggle then R.add_volume_envelope(t, {}, false) end
      end
    end
  end

  -- batch 2 part 3: MIDI takes (120 bpm 4/4 from the fake time map: 0.5 s per QN), stretch markers ------------------
  -- take.notes = { {s=, e=, ch=, p=, v=, mu=, sel=}, ... } ; take.ppq (per QN, default 960)
  function R.add_midi_item(tr, pos, len, notes, ppq)
    local it = R.add_item(tr, 0)
    it.pos, it.len = pos, len
    it.take.midi = true
    it.take.ppq = ppq or 960
    it.take.notes = notes or {}
    return it
  end
  function R.TakeIsMIDI(take) return take.midi == true end
  function R.MarkTrackItemsDirty(tr, it) R.dirty = (R.dirty or 0) + 1 end
  function R.CreateNewMIDIItemInProj(tr, t0, t1) return R.add_midi_item(tr, t0, t1 - t0, {}, 960) end
  function R.MIDI_InsertNote(take, sel, mu, s, e, ch, p, v) take.notes[#take.notes + 1] = { s = s, e = e, p = p, v = v, ch = ch, mu = mu }; return true end
  function R.TimeMap2_timeToQN(proj, t) return t / 0.5 end
  local function item_of_take(take)
    for _, pr in ipairs(projects) do for _, tr in ipairs(pr.tracks) do for _, it in ipairs(tr.items) do
      if it.take == take then return it end end end end
  end
  -- ppq 0 = item start (like a non-looped MIDI item)
  function R.MIDI_GetPPQPosFromProjQN(take, qn) return (qn - item_of_take(take).pos / 0.5) * take.ppq end
  function R.MIDI_GetProjQNFromPPQPos(take, ppq) return item_of_take(take).pos / 0.5 + ppq / take.ppq end
  function R.MIDI_GetProjTimeFromPPQPos(take, ppq) return item_of_take(take).pos + ppq / take.ppq * 0.5 end
  function R.MIDI_GetPPQPosFromProjTime(take, t) return (t - item_of_take(take).pos) / 0.5 * take.ppq end
  function R.MIDI_CountEvts(take) return 1, #take.notes, 0, 0 end
  function R.MIDI_GetNote(take, i)
    local n = take.notes[i + 1]
    if not n then return false end
    return true, n.sel or false, n.mu or false, n.s, n.e, n.ch or 0, n.p, n.v
  end
  function R.MIDI_SetNote(take, i, sel, mu, s, e, ch, p, v, nosort)
    local n = take.notes[i + 1]
    if not n then return false end
    if sel ~= nil then n.sel = sel end
    if mu ~= nil then n.mu = mu end
    if s ~= nil then n.s = s end
    if e ~= nil then n.e = e end
    if v ~= nil then n.v = v end
    take.unsorted = take.unsorted or nosort
    return true
  end
  function R.MIDI_DeleteNote(take, i) table.remove(take.notes, i + 1); return true end
  function R.MIDI_DisableSort(take) take.sort_off = true end
  function R.MIDI_Sort(take)
    table.sort(take.notes, function(a, b) return a.s < b.s end)
    take.sorted = (take.sorted or 0) + 1
  end
  function R.SetTakeStretchMarker(take, idx, pos, src)
    take.stretch_list = take.stretch_list or {}
    take.stretch_list[#take.stretch_list + 1] = { pos = pos, src = src }
    take.stretch = #take.stretch_list
    return #take.stretch_list - 1
  end
  function R.IsMediaItemSelected(it) return it.selected == true end
  return R
end

return F
