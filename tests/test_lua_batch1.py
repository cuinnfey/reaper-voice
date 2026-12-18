"""Batch 1 ops in the Lua bridge, run under lupa against tests/fake_reaper.lua. Not proof REAPER behaves the same."""
import pytest

from lua_harness import LuaBridge

pytest.importorskip("lupa")


@pytest.fixture
def b(tmp_path):
    return LuaBridge(tmp_path)


def g(b, name):
    return next(t["guid"] for t in b.state()["tracks"] if t["name"] == name)


def lua_track(b, name):
    return next(t for t in b.R.projects[1].tracks.values() if t.props.P_NAME == name)


def test_set_send_create_update_and_validation(b):
    b.tracks("Kick", "Reverb")
    k, r = g(b, "Kick"), g(b, "Reverb")
    res = b.ok("set_send", {"sources": [k], "dest": r, "db": -12, "mode": "pre_fx"})
    assert res["sends"][0]["created"] and abs(res["sends"][0]["db"] + 12) < 0.01
    res = b.ok("set_send", {"sources": [k], "dest": r, "db": -6})
    assert not res["sends"][0]["created"]                                       # no duplicate
    assert b.R.GetTrackNumSends(lua_track(b, "Kick"), 0) == 1
    assert lua_track(b, "Kick").sends[1].I_SENDMODE == 1                       # untouched by the second call
    assert b.err("set_send", {"sources": [k], "dest": k})["code"] == "bad_args"
    assert b.err("set_send", {"sources": [k], "dest": r, "mode": "sideways"})["code"] == "bad_args"
    assert b.err("set_send", {"sources": ["{x}"], "dest": r})["code"] == "not_found"
    b.tracks("Snare")
    assert b.err("set_send", {"sources": [g(b, "Snare")], "dest": r, "create": False})["code"] == "not_found"


def test_send_dest_falls_back_to_name_when_the_pointer_is_a_number(tmp_path):
    b = LuaBridge(tmp_path, send_dest_as_number=True)
    b.tracks("Kick", "Reverb")
    b.ok("set_send", {"sources": [g(b, "Kick")], "dest": g(b, "Reverb"), "db": -3})
    res = b.ok("set_send", {"sources": [g(b, "Kick")], "dest": g(b, "Reverb"), "db": -9})
    assert not res["sends"][0]["created"]


def test_fx_enable_and_mix(b):
    (kick,) = b.tracks("Kick")
    gk = kick.guid
    b.ok("add_fx", {"guid": gk, "fx": "ReaComp"})
    assert b.ok("fx_enable", {"guid": gk, "fx_index": 0, "enabled": False})["enabled"] is False
    assert b.ok("fx_enable", {"guid": gk, "fx_index": 0})["enabled"] is True                  # toggle
    assert b.err("fx_enable", {"guid": gk, "fx_index": 5})["code"] == "not_found"
    assert b.ok("set_fx_mix", {"guid": gk, "fx_index": 0, "wet_percent": 30})["wet_percent"] == 30
    assert b.ok("set_fx_mix", {"guid": gk, "fx_index": 0, "wet_percent": 500})["wet_percent"] == 100
    b.ok("add_fx", {"guid": gk, "fx": "ReaEQ"})
    assert "no wet control" in b.err("set_fx_mix", {"guid": gk, "fx_index": 1, "wet_percent": 10})["message"]


def test_add_fx_explicit_format_string_and_real_name(b):
    (kick,) = b.tracks("Kick")
    r = b.ok("add_fx", {"guid": kick.guid, "fx": "VST3: Fancy EQ (Vendor)"})
    assert r["offline"] is False and "Fancy EQ" in r["real_name"]
    r = b.ok("add_fx", {"guid": kick.guid, "fx": "VST: ReaComp (Cockos)"})
    assert b.state()["tracks"][0]["fx"][-1] == "ReaComp"
    assert b.ok("list_installed_fx")["entries"][0] == "VST: ReaEQ (Cockos)"          # raw strings with the format kept


def test_get_fx_params_names_only_and_single_param_do_not_probe(b):
    (kick,) = b.tracks("Kick")
    b.ok("add_fx", {"guid": kick.guid, "fx": "VST: ReaComp (Cockos)"})
    r = b.ok("get_fx_params", {"guid": kick.guid, "fx_index": 0, "names_only": True})["params"]
    assert [p["name"] for p in r][:2] == ["Thresh", "Ratio"] and "min" not in r[0]
    r = b.ok("get_fx_params", {"guid": kick.guid, "fx_index": 0, "params": ["Ratio"]})["params"]
    assert [p["name"] for p in r] == ["Ratio"] and "min" in r[0]


def test_loop_goto_and_clear(b):
    b.tracks("Kick")
    r = b.ok("set_loop", {"start": {"bar": 5}, "end": {"bar": 10}})
    assert (r["start"], r["end"], r["repeat_on"]) == (8.0, 18.0, True)
    assert b.err("set_loop", {"start": {"bar": 9}, "end": {"bar": 5}})["code"] == "bad_args"
    assert b.err("set_loop", {"start": {"marker": "nope"}, "end": {"bar": 5}})["code"] == "not_found"
    assert b.err("set_loop", {"start": "5", "end": {"bar": 5}})["code"] == "bad_args"
    b.ok("marker", {"action": "add", "name": "Chorus", "position": "40"})
    b.ok("marker", {"action": "add", "name": "Outro", "position": "60"})
    r = b.ok("set_loop", {"region_or_marker": "chorus"})
    assert (r["start"], r["end"]) == (40.0, 60.0)                                  # marker: to the next marker
    r = b.ok("set_loop", {"start": {"seconds": 1}, "end": {"seconds": 2}, "enable": False})
    assert r["repeat_on"] is False
    b.ok("clear_loop")
    assert b.R.projects[1].loop_range[1] == 0 and b.R.projects[1].rep == 0
    assert b.ok("goto_position", {"position": {"bar": 17}})["time"] == 32.0
    assert b.ok("goto_position", {"relative_bars": -4})["time"] == 24.0
    assert b.ok("goto_position", {"relative_bars": -999})["time"] == 0.0
    assert b.ok("goto_position", {"marker": "outro"})["time"] == 60.0
    assert b.err("goto_position", {})["code"] == "bad_args"
    assert b.err("goto_position", {"marker": "zzz"})["code"] == "not_found"
    b.ok("goto_position", {"position": {"seconds": 3}, "play": True})
    assert b.R.seek_flag is True and b.state()["transport"] == "playing"


def test_create_rename_color(b):
    b.tracks("Kick", "Snare")
    r = b.ok("create_track", {"name": "Vox", "after": g(b, "Kick"), "color": {"r": 220, "g": 50, "b": 47}})
    assert [t["name"] for t in b.state()["tracks"]] == ["Kick", "Vox", "Snare"]
    assert b.state()["tracks"][1]["color"] == (220 << 16 | 50 << 8 | 47)
    r = b.ok("create_track", {"name": "Pad", "count": 2})
    assert [t["name"] for t in r["tracks"]] == ["Pad 1", "Pad 2"] and b.state()["tracks"][-1]["name"] == "Pad 2"
    assert b.err("create_track", {"name": "X", "count": 99})["code"] == "bad_args"
    assert b.err("create_track", {"name": "X", "color": {"r": 1}})["code"] == "bad_args"
    assert b.ok("rename_track", {"guid": g(b, "Vox"), "name": "Lead"})["old"] == "Vox"
    assert b.err("rename_track", {"guid": g(b, "Lead"), "name": ""})["code"] == "bad_args"
    b.ok("color_track", {"guids": [g(b, "Lead")], "rgb": None})
    assert b.state()["tracks"][1]["color"] == 0


def test_clear_states(b):
    b.tracks("Kick", "Snare")
    ks = g(b, "Kick")
    for n in ("Kick", "Snare"):
        t = lua_track(b, n)
        t.props.I_SOLO, t.props.B_MUTE, t.props.I_RECARM = 1, 1, 1
    b.ok("clear_states", {"kind": "solo"})
    assert b.R.solo_all == 0 and not any(t["soloed"] for t in b.state()["tracks"])
    b.ok("clear_states", {"kind": "mute", "guids": [ks]})
    assert [t["muted"] for t in b.state()["tracks"]] == [False, True]
    b.ok("clear_states", {"kind": "arm"})
    assert not any(t["armed"] for t in b.state()["tracks"])
    assert b.err("clear_states", {"kind": "zap"})["code"] == "bad_args"


def test_phase_and_width(b):
    b.tracks("Snare")
    gs = g(b, "Snare")
    r = b.ok("set_phase_width", {"guids": [gs], "invert": True, "width": 0})
    assert r["tracks"][0]["phase_inverted"] is True and r["tracks"][0]["width"] == 0
    r = b.ok("set_phase_width", {"guids": [gs], "width": 5})
    assert r["tracks"][0]["width"] == 1 and r["tracks"][0]["phase_inverted"] is True          # clamped, phase untouched


def test_reads_describe_tempo_markers_channels(b):
    kick, rev = b.tracks("Kick", "Reverb")
    b.ok("set_send", {"sources": [kick.guid], "dest": rev.guid, "db": -12})
    b.ok("add_fx", {"guid": kick.guid, "fx": "ReaComp"})
    b.ok("fx_enable", {"guid": kick.guid, "fx_index": 0, "enabled": False})
    d = b.ok("describe_track", {"guid": kick.guid})
    assert d["fx"] == [{"index": 0, "name": "ReaComp", "enabled": False}] and d["sends"][0]["dest"] == "Reverb"
    assert d["sends"][0]["db"] == -12 and d["input"]["kind"] == "mono" and d["device"] == "Fake Interface"
    assert b.ok("get_tempo") == {"bpm": 120.0, "project_bpm": 120.0, "num": 4, "den": 4}
    b.ok("marker", {"action": "add", "name": "Verse", "position": "30"})
    assert b.ok("list_markers")["markers"][0]["name"] == "Verse"
    assert b.ok("track_channels", {"guid": kick.guid}) == {"channels": 1, "source": "input"}      # no items yet: the input
    kick["items"][1] = b.lua.table_from({"guid": "{I}", "take": b.lua.table_from({"src": b.lua.table_from({"ch": 1})})})
    assert b.ok("track_channels", {"guid": kick.guid}) == {"channels": 1, "source": "item"}


@pytest.mark.parametrize("value,kind,channel", [(0, "mono", 1), (2, "mono", 3), (1024 + 2, "stereo", 3),
                                                (2048, "multi", 1), (4096 + 63 * 32, "midi", None), (-1, "none", None)])
def test_input_info_decodes_i_recinput(b, value, kind, channel):
    (kick,) = b.tracks("Kick")
    kick.props.I_RECINPUT = value
    kick.props.I_RECMON = 1
    r = b.ok("input_info", {"guids": [kick.guid]})
    t = r["tracks"][0]
    assert t["kind"] == kind and t.get("channel") == channel and t["monitor"] == 1 and r["device"] == "Fake Interface"
    if kind == "midi":
        assert t["midi_device"] == 63 and t["midi_channel"] == 0
    if kind == "stereo":
        assert t["names"] == ["Input 3", "Input 4"]


def test_input_info_all_and_armed_and_no_device(tmp_path):
    b = LuaBridge(tmp_path, no_device=True)
    k, s = b.tracks("Kick", "Snare")
    s.props.I_RECARM = 1
    assert len(b.ok("input_info", {})["tracks"]) == 2
    r = b.ok("input_info", {"scope": "armed"})
    assert [t["name"] for t in r["tracks"]] == ["Snare"] and r.get("device") is None


def test_sidechain_reacomp(b):
    kick, bass = b.tracks("Kick", "Bass")
    r = b.ok("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx": "VST: ReaComp (Cockos)", "amount": "heavy"})
    assert r["fx"] == "ReaComp" and r["nchan"] == 4 and r["missing"] == []
    assert r["set"]["detector_input"] == "Auxiliary Input L+R"                         # found by scanning the display, not by index
    assert kick.sends[1].dest.guid == bass.guid and kick.sends[1].I_DSTCHAN == 2                 # channels 3/4
    assert bass.props.I_NCHAN == 4
    comp = bass.fx[1]
    names = {p.name: p for p in comp.params.values()}
    assert abs(float(r["set"]["thresh"]) + 30) < 0.5 and abs(float(r["set"]["ratio"]) - 8) < 0.5
    assert 1 / 3 <= names["Detector input"].norm < 2 / 3                                  # the 2nd of 3 options
    # second run reuses the send and the compressor
    r = b.ok("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx_index": 0})
    assert b.R.GetTrackNumSends(kick, 0) == 1 and r["fx_index"] == 0
    assert b.err("setup_sidechain", {"trigger": kick.guid, "target": kick.guid, "fx_index": 0})["code"] == "bad_args"
    assert b.err("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx_index": 0, "amount": "huge"})["code"] == "bad_args"
    assert b.err("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx": "NoSuchThing"})["code"] == "not_found"


def test_sidechain_third_party_pin_mappings_and_refusals(b):
    kick, bass = b.tracks("Kick", "Bass")
    b.ok("add_fx", {"guid": bass.guid, "fx": "VST3: Fancy EQ (Vendor)"})
    assert "no sidechain input" in b.err("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx_index": 0})["message"]
    bass.fx[1].inpins = 4
    r = b.ok("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx_index": 0})
    assert bass.fx[1].pins.i2 == 4 and bass.fx[1].pins.i3 == 8 and "no switch" in r["note"]    # track channels 3 and 4; Fancy EQ has no key switch
    assert set(r["missing"]) == {"ratio", "attack", "release"}                                     # reported, not guessed; Thresh exists in this fake


def test_sidechain_waves_variant_switch_and_pins(b):
    kick, bass = b.tracks("Kick", "Bass")
    r = b.ok("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx": "VST3: C6-SideChain Stereo (Waves)"})
    fx = bass.fx[1]
    assert [fx.pins["i" + str(n)] for n in range(4)] == [1, 2, 4, 8] and bass.props.I_NCHAN == 4
    assert r["set"]["switch"] == "SideChain = External" and [p["mask"] for p in r["set"]["pins"]] == [1, 2, 4, 8]
    ps = {p.name: p for p in fx.params.values()}
    assert ps["SideChain"].norm == 1.0 and ps["SideChain Listen"].norm == 0 and ps["Side Chain Expert Mode"].norm == 0          # the listen button is left alone
    assert "missing" in r and "ratio" not in r["missing"]


def test_sidechain_mono_variant_maps_one_key_pin(b):
    kick, bass = b.tracks("Kick", "Bass")
    b.ok("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx": "VST3: C6-SideChain Mono (Waves)"})
    fx = bass.fx[1]
    assert fx.pins.i0 == 1 and fx.pins.i1 == 4


def test_sidechain_two_in_one_out_means_mono_with_key(b):
    kick, bass = b.tracks("Kick", "Bass")
    b.ok("add_fx", {"guid": bass.guid, "fx": "VST3: Fancy EQ (Vendor)"})
    bass.fx[1].inpins, bass.fx[1].outpins = 2, 1                 # a Waves Mono dynamics plugin as it reports itself
    b.ok("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx_index": 0})
    assert bass.fx[1].pins.i0 == 1 and bass.fx[1].pins.i1 == 4


def test_sidechain_plain_stereo_two_pins_refused_and_rolled_back(b):
    kick, bass = b.tracks("Kick", "Bass")
    b.ok("add_fx", {"guid": bass.guid, "fx": "VST3: Fancy EQ (Vendor)"})
    n = b.R.GetTrackNumSends(kick, 0)
    e = b.err("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx_index": 0})
    assert "no sidechain input" in e["message"] and b.R.GetTrackNumSends(kick, 0) == n and (bass.props.I_NCHAN or 2) == 2


def test_sidechain_pin_mapping_refused_by_plugin(tmp_path):
    b = LuaBridge(tmp_path, no_pins=True)
    kick, bass = b.tracks("Kick", "Bass")
    b.ok("add_fx", {"guid": bass.guid, "fx": "VST3: Fancy EQ (Vendor)"})
    bass.fx[1].inpins = 4
    assert "pin mappings" in b.err("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx_index": 0})["message"]


def test_every_new_write_is_one_undo_block(b):
    kick, rev = b.tracks("Kick", "Reverb")
    for op, args in [("set_send", {"sources": [kick.guid], "dest": rev.guid}),
                     ("setup_sidechain", {"trigger": kick.guid, "target": rev.guid, "fx": "VST: ReaComp (Cockos)"}),
                     ("create_track", {"name": "x"}), ("set_loop", {"start": {"bar": 1}, "end": {"bar": 3}}),
                     ("clear_states", {"kind": "solo"})]:
        n = len(b.undo())
        b.ok(op, args, label=f"Voice: {op}")
        new = b.undo()[n:]
        assert [u[0] for u in new] == ["begin", "end"] and new[1][1] == f"Voice: {op}", op
    n = len(b.undo())
    b.ok("describe_track", {"guid": kick.guid})
    assert len(b.undo()) == n                                                           # reads open no block


# ---- live failure on 7.58: ReaComp's detector parameter was not found ----
def test_sidechain_finds_a_detector_parameter_with_another_name(tmp_path):
    b = LuaBridge(tmp_path, reacomp_detector_name="Sidechain source", reacomp_options=["Main", "Aux L+R"])
    kick, bass = b.tracks("Kick", "Bass")
    r = b.ok("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx": "VST: ReaComp (Cockos)"})
    assert r["set"]["detector_input"] == "Aux L+R" and r["set"]["detector_param"] == "Sidechain source"


def test_sidechain_refusal_leaves_nothing_behind_and_logs_every_param(tmp_path):
    b = LuaBridge(tmp_path, reacomp_no_detector=True)
    kick, bass = b.tracks("Kick", "Bass")
    n_undo = len(b.undo())
    e = b.err("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx": "VST: ReaComp (Cockos)"})
    assert e["code"] == "refused" and "bridge.log" in e["message"]
    assert b.R.TrackFX_GetCount(bass) == 0                              # the ReaComp it added is gone again
    assert b.R.GetTrackNumSends(kick, 0) == 0 and b.R.GetMediaTrackInfo_Value(bass, "I_NCHAN") == 2
    log = (b.spool / "bridge.log").read_text()
    assert "ReaComp parameters on this REAPER:" in log and "Thresh = " in log and "Release = " in log
    u = [x[0] for x in b.undo()[n_undo:]]
    assert u == ["begin", "end"]                                         # the undo block was closed


def test_sidechain_refusal_with_existing_send_and_compressor_restores_them(tmp_path):
    b = LuaBridge(tmp_path, reacomp_no_detector=True)
    kick, bass = b.tracks("Kick", "Bass")
    b.ok("add_fx", {"guid": bass.guid, "fx": "ReaComp"})
    b.ok("set_send", {"sources": [kick.guid], "dest": bass.guid, "db": -6})
    assert b.err("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx_index": 0})["code"] == "refused"
    assert b.R.TrackFX_GetCount(bass) == 1 and b.R.GetTrackNumSends(kick, 0) == 1      # nothing of the user's was removed
    assert kick.sends[1].I_DSTCHAN == 0 and b.R.GetMediaTrackInfo_Value(bass, "I_NCHAN") == 2


def test_sidechain_pin_refusal_rolls_back_send_and_channels(tmp_path):
    b = LuaBridge(tmp_path, no_pins=True)
    kick, bass = b.tracks("Kick", "Bass")
    b.R.add_fx_direct(bass, "Other", b.lua.table_from({}))
    bass.fx[1].inpins = 4
    assert b.err("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx_index": 0})["code"] == "refused"
    assert b.R.GetTrackNumSends(kick, 0) == 0 and b.R.GetMediaTrackInfo_Value(bass, "I_NCHAN") == 2 and b.R.TrackFX_GetCount(bass) == 1


def test_sidechain_uses_reacomps_signin_number_as_on_reaper_758(tmp_path):
    """Live 2026-12-17: ReaComp lists 'SignIn' 0..1084 (display '0') and no text containing 'aux'."""
    b = LuaBridge(tmp_path, reacomp_live=True)
    kick, bass = b.tracks("Kick", "Bass")
    r = b.ok("setup_sidechain", {"trigger": kick.guid, "target": bass.guid, "fx": "VST: ReaComp (Cockos)"})
    assert r["set"]["detector_param"] == "SignIn" and r["set"]["detector_input"].endswith("reads 2.00")
    p = next(x for x in bass.fx[1].params.values() if x.name == "SignIn")
    assert abs(p.norm * 1084 - 2) < 0.01 and kick.sends[1].I_DSTCHAN == 2


def test_trim_env_is_one_static_point_and_never_touches_the_volume_envelope(b):
    kick, bass = b.tracks("Kick", "Bass")
    b.R.add_volume_envelope(bass, b.lua.table_from([{"t": 0, "v": 0.5}, {"t": 5, "v": 0.7}], recursive=True), True)
    for am in (0, 1, 2, 3, 4):
        bass.props.I_AUTOMODE = am
    r = b.ok("trim_tracks", {"tracks": [{"guid": kick.guid, "db": -3}, {"guid": bass.guid, "db": -3}], "method": "trim_env"})
    assert [t["now_db"] for t in r["tracks"]] == [-3.0, -3.0]
    r = b.ok("trim_tracks", {"tracks": [{"guid": bass.guid, "db": -3}], "method": "trim_env"})          # accumulates
    assert r["tracks"][0]["now_db"] == -6.0
    assert [(p.t, p.v) for p in bass.env.Volume.points.values()] == [(0, 0.5), (5, 0.7)]               # user's curve untouched
    info = b.ok("trim_info", {"guids": [bass.guid]})["tracks"][0]
    assert info["trim_env_db"] == -6.0 and info["trim_env_points"] == 1 and info["vol_env"] and abs(info["fader_db"]) < 1e-6


def test_trim_env_refuses_a_trim_curve_of_the_user(b):
    (bass,) = b.tracks("Bass")
    b.R.add_trim_envelope(bass, b.lua.table_from([{"t": 0, "v": 1.0}, {"t": 2, "v": 0.5}], recursive=True), True)
    e = b.err("trim_tracks", {"tracks": [{"guid": bass.guid, "db": -3}], "method": "trim_env"})
    assert e["code"] == "refused" and "own automation" in e["message"]


def test_trim_fader_and_bad_method(b):
    (bass,) = b.tracks("Bass")
    r = b.ok("trim_tracks", {"tracks": [{"guid": bass.guid, "db": -6}], "method": "fader"})
    assert abs(r["tracks"][0]["now_db"] + 6) < 0.01
    assert b.err("trim_tracks", {"tracks": [{"guid": bass.guid, "db": -6}], "method": "nope"})["code"] == "bad_args"
