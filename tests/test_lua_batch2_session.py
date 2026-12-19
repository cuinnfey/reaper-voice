"""Batch 2 part 1 ops in the Lua bridge, run under lupa against tests/fake_reaper.lua. Not proof REAPER behaves the same."""
import pytest

from lua_harness import LuaBridge

pytest.importorskip("lupa")


@pytest.fixture
def b(tmp_path):
    return LuaBridge(tmp_path)


def g(b, name):
    return next(t["guid"] for t in b.state()["tracks"] if t["name"] == name)


def lt(b, name):
    return next(t for t in b.R.projects[1].tracks.values() if t.props.P_NAME == name)


def T(b, x):
    """Python list/dict -> Lua table (the fake REAPER indexes and counts with Lua semantics)."""
    return b.lua.table_from(x, recursive=True)


def env(b, track, points, active=True, items=()):
    return b.R.add_volume_envelope(track, T(b, [{"t": t, "v": v} for t, v in points]), active,
                                   T(b, [{"points": [{"t": t, "v": v} for t, v in it]} for it in items]))


def amp(db):
    return 10 ** (db / 20)


def test_version_and_blocks(b):
    assert b.M.VERSION == "0.10.0-batch3c"
    b.tracks("Kick")
    b.ok("shift_volume", {"tracks": [{"guid": g(b, "Kick"), "db": -3}]})
    u = [x[0] for x in b.undo()]
    assert u.count("begin") == u.count("end") == 1                       # one undo block per write
    n = len(b.undo())
    b.ok("render_set", {"settings": {"RENDER_SETTINGS": 0}})
    b.ok("render_get")
    b.ok("track_volume_mode", {"guids": [g(b, "Kick")]})
    assert len(b.undo()) == n                                            # settings and reads add no undo entry


def test_shift_volume_fader_and_clamp(b):
    b.tracks("Kick")
    k = g(b, "Kick")
    r = b.ok("shift_volume", {"tracks": [{"guid": k, "db": -6}]})
    assert r["tracks"][0]["via"] == "fader" and abs(lt(b, "Kick").props.D_VOL - amp(-6)) < 1e-9
    b.ok("shift_volume", {"tracks": [{"guid": k, "db": 40}]})
    assert abs(lt(b, "Kick").props.D_VOL - amp(12)) < 1e-9
    assert b.err("shift_volume", {"tracks": [{"guid": k, "db": "x"}]})["code"] == "bad_args"
    assert b.err("shift_volume", {"tracks": [{"guid": "{nope}", "db": 1}]})["code"] == "not_found"
    assert b.err("shift_volume", {"tracks": []})["code"] == "bad_args"


def test_shift_volume_moves_envelope_points_in_the_envelopes_scaling(tmp_path):
    b = LuaBridge(tmp_path, env_scaling=1)                               # fake mode 1: amplitude = value squared
    (kick,) = b.tracks("Kick")
    e = env(b, kick, [(0, 0.5), (1, 0.25)], items=[[(0, 0.5)]])
    kick.props.I_AUTOMODE = 1
    r = b.ok("shift_volume", {"tracks": [{"guid": kick.guid, "db": -6.0206}]})
    assert r["tracks"][0]["via"] == "envelope" and r["points"] == 3 and r["tracks"][0]["clamped"] == 0
    # amp = v^2, so a -6.02 dB move halves the amplitude and divides v by sqrt(2)
    assert e.points[1].v == pytest.approx(0.5 / 2 ** 0.5, rel=1e-3) and e.points[2].v == pytest.approx(0.25 / 2 ** 0.5, rel=1e-3)
    assert e["items"][1].points[1].v == pytest.approx(0.5 / 2 ** 0.5, rel=1e-3)
    assert kick.props.D_VOL == 1.0                                       # fader untouched
    b.ok("shift_volume", {"tracks": [{"guid": kick.guid, "db": 40}]})
    assert e.points[1].v == pytest.approx(amp(12) ** 0.5, rel=1e-3)    # clamped at +12 dB amplitude
    assert b.ok("shift_volume", {"tracks": [{"guid": kick.guid, "db": 1}]})["tracks"][0]["clamped"] == 2     # the first point and the automation-item point sit at the cap, the middle one does not


def test_shift_volume_refuses_write_mode_before_changing_anything(b):
    k, s = b.tracks("Kick", "Snare")
    env(b, s, [(0, 1.0)])
    s.props.I_AUTOMODE = 3
    e = b.err("shift_volume", {"tracks": [{"guid": k.guid, "db": -3}, {"guid": s.guid, "db": -3}]})
    assert e["code"] == "refused" and "Snare" in e["message"] and "read" in e["message"]
    assert k.props.D_VOL == 1.0 and s.env.Volume.points[1].v == 1.0      # nothing moved
    r = b.ok("shift_volume", {"tracks": [{"guid": s.guid, "db": -6.0206}], "fader_modes": [3]})   # probe said: fader is a trim here
    assert r["tracks"][0]["via"] == "fader" and s.props.D_VOL == pytest.approx(0.5, rel=1e-3)


def test_inactive_envelope_is_ignored(b):
    (k,) = b.tracks("Kick")
    env(b, k, [(0, 1.0)], active=False)
    r = b.ok("shift_volume", {"tracks": [{"guid": k.guid, "db": -6.0206}]})
    assert r["tracks"][0]["via"] == "fader" and k.env.Volume.points[1].v == 1.0


def test_track_volume_mode_read(tmp_path):
    b = LuaBridge(tmp_path, panlaw="0.707")
    k, s = b.tracks("Kick", "Snare")
    env(b, k, [(0, 1.0), (1, 1.0)], items=[[(0, 1.0)]])
    k.props.I_AUTOMODE = 1
    r = b.ok("track_volume_mode", {"guids": [k.guid, s.guid]})
    a, c = r["tracks"]
    assert a["env_active"] and a["points"] == 3 and a["autoitems"] == 1 and a["automode"] == 1
    assert not c["env_active"] and c["points"] == 0 and c["panlaw"] == -1 and c["width"] == 1 and c["panmode"] == 0
    assert r["project_panlaw"] == 0.707
    (tmp_path / "x").mkdir()
    assert "project_panlaw" not in LuaBridge(tmp_path / "x", panlaw=None).ok("track_volume_mode", {"guids": []})


def test_probe_fader_both_outcomes_and_cleans_up(tmp_path):
    for modes, want in (([0], {0: True, 1: False}), ([], {0: False, 1: False}), ([0, 1], {0: True, 1: True})):
        sub = tmp_path / f"p{len(modes)}{sum(modes)}"
        sub.mkdir()
        b = LuaBridge(sub, fader_offset_modes=modes)
        (k,) = b.tracks("Kick")
        k.props.I_SELECTED = 1
        r = b.ok("probe_fader")
        assert {m["automode"]: m["fader_is_offset"] for m in r["modes"]} == want
        assert r["scaling_roundtrip"] == 0.5 and r["scaling_mode"] == 0
        assert [t.props.P_NAME for t in b.R.projects[1].tracks.values()] == ["Kick"]       # scratch track deleted
        assert k.props.I_SELECTED == 1                                              # selection restored


def test_probe_fader_without_an_envelope(tmp_path):
    b = LuaBridge(tmp_path, no_env_toggle=True)
    b.tracks("Kick")
    r = b.ok("probe_fader")
    assert "no Volume envelope" in r["notes"][0] and len(b.R.projects[1].tracks) == 1


def test_stereo_fix(b):
    k, s = b.tracks("Gtr", "Keys")
    i1, i2 = b.R.add_item(k, 2), b.R.add_item(k, 2)
    r = b.ok("stereo_fix", {"tracks": [{"guid": k.guid, "chanmode": 2, "width": 0, "panmode": 5, "panlaw": 0.707, "pan": -1,
                                        "gain_db": -6.0206, "name": "Gtr M"}]})
    assert r["tracks"][0]["items"] == 2 and r["tracks"][0]["via"] == "fader"
    assert i1.take.props.I_CHANMODE == 2 and i2.take.props.I_CHANMODE == 2
    assert k.props.D_WIDTH == 0 and k.props.I_PANMODE == 5 and k.props.D_PANLAW == 0.707 and k.props.D_PAN == -1
    assert k.props.D_VOL == pytest.approx(0.5, rel=1e-3) and k.props.P_NAME == "Gtr M"
    assert b.err("stereo_fix", {"tracks": [{"guid": s.guid, "chanmode": 9}]})["code"] == "bad_args"
    assert b.err("stereo_fix", {"tracks": [{"guid": s.guid, "gain_db": "x"}]})["code"] == "bad_args"
    assert s.props.D_WIDTH is None or s.props.D_WIDTH == 1.0
    env(b, s, [(0, 1.0)])
    s.props.I_AUTOMODE = 2
    assert b.err("stereo_fix", {"tracks": [{"guid": k.guid, "width": 0.5}, {"guid": s.guid, "gain_db": 3}]})["code"] == "refused"
    assert k.props.D_WIDTH == 0                                         # still the old value: the refusal came before any write


def test_make_bus_creates_reuses_and_sends(b):
    v, bv, k = b.tracks("Lead", "BV", "Kick")
    b.ok("add_fx", {"guid": v.guid, "fx": "ReaComp"})                    # just to make sure nothing else is touched
    r = b.ok("make_bus", {"sources": [v.guid, bv.guid], "name": "Vox Verb", "kind": "reverb", "after": bv.guid,
                          "plugin": "VST: ReaComp (Cockos)", "send_db": -12})
    assert r["created"] and r["name"] == "Vox Verb" and [s["created"] for s in r["sends"]] == [True, True]
    names = [t.props.P_NAME for t in b.R.projects[1].tracks.values()]
    assert names == ["Lead", "BV", "Vox Verb", "Kick"]                   # right after "BV"
    bus = lt(b, "Vox Verb")
    assert len(bus.fx) == 1 and v.sends[1].D_VOL == pytest.approx(amp(-12), rel=1e-3) and v.sends[1].I_SENDMODE == 0
    assert r["notes"] == ["no dry control found"]                         # ReaComp has no Dry parameter: said, not guessed
    r2 = b.ok("make_bus", {"sources": [v.guid, k.guid], "name": "Vox Verb", "bus": r["bus"], "send_db": -9, "pre_fader": True})
    assert not r2["created"] and [s["created"] for s in r2["sends"]] == [False, True]
    assert len(bus.fx) == 1 and v.sends[1].D_VOL == pytest.approx(amp(-9), rel=1e-3) and v.sends[1].I_SENDMODE == 3
    assert b.R.GetTrackNumSends(v, 0) == 1                                # no second send to the same bus
    assert b.err("make_bus", {"sources": [], "name": "x"})["code"] == "bad_args"
    assert b.err("make_bus", {"sources": [v.guid], "name": ""})["code"] == "bad_args"
    assert b.err("make_bus", {"sources": ["{none}"], "name": "x"})["code"] == "not_found"
    assert b.err("make_bus", {"sources": [v.guid], "name": "X", "plugin": "VST: Nope (None)"})["code"] == "not_found"


def test_make_bus_sets_wet_and_dry_on_reverb(b):
    (v,) = b.tracks("Lead")
    # a plugin with Wet and Dry parameters
    r = b.ok("make_bus", {"sources": [v.guid], "name": "Verb", "kind": "reverb", "plugin": "VST: ReaComp (Cockos)"})
    bus = lt(b, "Verb")
    wet = next(p for p in bus.fx[1].params.values() if p.name == "Wet")
    assert wet.norm == 1.0                                                # :wet found by name in the fake and set to 100%
    assert "no dry control found" in r["notes"]                          # ReaComp has no Dry param: said, not guessed


def test_offline_plugin_fails_the_bus(tmp_path):
    b = LuaBridge(tmp_path, offline=True)
    (v,) = b.tracks("Lead")
    e = b.err("make_bus", {"sources": [v.guid], "name": "Verb", "plugin": "VST: ReaComp (Cockos)"})
    assert e["code"] == "refused" and "offline" in e["message"]


def with_presets(b, tr, names, values=None):
    fx = tr.fx[1]
    fx.presets = T(b, names)
    if values:
        fx.preset_values = T(b, values)


def test_presets_info_scan_step_and_restore(b):
    (k,) = b.tracks("Kick")
    b.ok("add_fx", {"guid": k.guid, "fx": "ReaComp"})
    with_presets(b, k, ["A", "B", "C"], [[0.1], [0.2], [0.3]])
    k.fx[1].preset_index = 1
    k.fx[1].params[1].norm = 0.77                                         # user tweaked after loading preset B
    info = b.ok("preset_info", {"guid": k.guid, "fx_index": 0})
    assert (info["index"], info["count"], info["name"]) == (1, 3, "B") and info["fx"] == "ReaComp"
    r = b.ok("preset_scan", {"guid": k.guid, "fx_index": 0})
    assert r["names"] == ["A", "B", "C"] and k.fx[1].preset_index == 1 and k.fx[1].params[1].norm == 0.77
    assert b.ok("preset_step", {"guid": k.guid, "fx_index": 0, "action": "next"})["name"] == "C"
    assert b.ok("preset_step", {"guid": k.guid, "fx_index": 0, "action": "next"})["name"] == "A"          # wraps
    assert b.ok("preset_step", {"guid": k.guid, "fx_index": 0, "action": "previous"})["name"] == "C"
    assert b.ok("preset_step", {"guid": k.guid, "fx_index": 0, "action": "index", "value": 1})["name"] == "B"
    assert b.ok("preset_step", {"guid": k.guid, "fx_index": 0, "action": "name", "value": "C"})["index"] == 2
    assert b.err("preset_step", {"guid": k.guid, "fx_index": 0, "action": "index", "value": 9})["code"] == "bad_args"
    assert b.err("preset_step", {"guid": k.guid, "fx_index": 0, "action": "name", "value": "Z"})["code"] == "not_found"
    assert b.err("preset_step", {"guid": k.guid, "fx_index": 0, "action": "sideways"})["code"] == "bad_args"
    assert b.err("preset_info", {"guid": k.guid, "fx_index": 4})["code"] == "not_found"


def test_scan_with_no_current_preset_and_long_scan_heartbeat(b):
    (k,) = b.tracks("Kick")
    b.ok("add_fx", {"guid": k.guid, "fx": "ReaComp"})
    with_presets(b, k, [f"P{i}" for i in range(60)])
    k.fx[1].params[1].norm = 0.31
    b.R.heartbeats = 0
    r = b.ok("preset_scan", {"guid": k.guid, "fx_index": 0})
    assert len(r["names"]) == 60 and r["index"] == -1 and k.fx[1].params[1].norm == 0.31
    assert b.ok("preset_step", {"guid": k.guid, "fx_index": 0, "action": "next"})["index"] == 0    # no current preset: REAPER's own navigate
    (e,) = b.tracks("Empty")
    b.ok("add_fx", {"guid": e.guid, "fx": "ReaComp"})
    assert "no presets" in b.err("preset_step", {"guid": e.guid, "fx_index": 0, "action": "next"})["message"]


def test_fx_snapshot_and_restore(b):
    (k,) = b.tracks("Kick")
    b.ok("add_fx", {"guid": k.guid, "fx": "ReaComp"})
    with_presets(b, k, ["A", "B"], [[0.1], [0.9]])
    k.fx[1].preset_index = 0
    snap = b.ok("fx_snapshot", {"guid": k.guid, "fx_index": 0})
    assert snap["index"] == 0 and len(snap["params"]) == 6
    b.ok("preset_step", {"guid": k.guid, "fx_index": 0, "action": "index", "value": 1})
    k.fx[1].params[2].norm = 0.42
    assert k.fx[1].params[1].norm == 0.9
    b.ok("fx_restore", {"guid": k.guid, "fx_index": 0, "params": snap["params"], "preset_index": snap["index"]})
    assert k.fx[1].preset_index == 0 and [round(p.norm, 4) for p in k.fx[1].params.values()] == [round(x, 4) for x in snap["params"]]
    assert b.err("fx_restore", {"guid": k.guid, "fx_index": 0, "params": "no"})["code"] == "bad_args"


def test_render_get_set_run(b):
    b.tracks("Kick")
    r = b.ok("render_get")
    assert r["settings"]["RENDER_BOUNDSFLAG"] == 1 and r["strings"]["RENDER_FORMAT"] == "evaw"
    assert r["targets"] == ["/Projects/Song/Renders/Song.wav"] and r["regions"] == 0 and "time_selection" not in r
    b.ok("render_set", {"settings": {"RENDER_SETTINGS": 2, "RENDER_NORMALIZE": 1}, "strings": {"RENDER_PATTERN": "$project_2"}})
    r = b.ok("render_get")
    assert r["settings"]["RENDER_SETTINGS"] == 2 and r["targets"] == ["/Projects/Song/Renders/Song_2.wav"]
    assert b.err("render_set", {"settings": {"RENDER_SETTINGS": "x"}})["code"] == "bad_args"
    out = b.ok("render_run")
    assert out["action"] == 42230 and out["summary"] == "" and b.R.rendered == 1
    assert ["Main_OnCommand", 42230] in b.calls()


def test_render_run_refuses_without_the_auto_close_action(tmp_path):
    b = LuaBridge(tmp_path, no_actions=True)
    e = b.err("render_run")
    assert e["code"] == "refused" and "auto-close" in e["message"]
    assert not any(c[0] == "Main_OnCommand" for c in b.calls())


def test_render_time_selection_and_regions(b):
    b.tracks("Kick")
    for i in range(3):
        b.R.AddProjectMarker2(0, True, i * 2.0, i * 2.0 + 1.0, f"r{i}", -1, 0)
    b.R.projects[1].loop_range = T(b, [2.0, 5.0])
    r = b.ok("render_get")
    assert r["regions"] == 3 and r["time_selection"]["start"] == 2.0 and r["time_selection"]["end"] == 5.0


def test_list_actions(b):
    r = b.ok("list_actions", {"query": "render"})
    assert [a["id"] for a in r["actions"]] == [42230]
    assert len(b.ok("list_actions", {"limit": 2})["actions"]) == 2
