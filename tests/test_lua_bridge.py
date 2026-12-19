"""The Lua bridge, run under lupa against a fake REAPER API (tests/fake_reaper.lua).

These tests check the Lua logic and the spool protocol. They cannot show that real REAPER
behaves like the fake: see PHASE4A_DONE.md for the calls that need a manual check.
"""
import json
import re
import time
from pathlib import Path

import pytest

pytest.importorskip("lupa")
from lua_harness import BRIDGE_LUA, LOADER_LUA, LuaBridge  # noqa: E402

from reaper_voice.reaper_bridge import protocol  # noqa: E402
from reaper_voice.reaper_bridge.mock import MockReaperClient  # noqa: E402


@pytest.fixture
def b(tmp_path):
    return LuaBridge(tmp_path)


def fxs(track):
    return [f["name"] for f in track["fx"].values()]


def by_name(state, name):
    return next(t for t in state["tracks"] if t["name"] == name)


# ---------------- plumbing ----------------
def test_script_is_listed_in_api_calls_doc():
    """Every reaper.* function the script calls must appear in API_CALLS.md (copied from the official docs)."""
    lua = BRIDGE_LUA.read_text() + LOADER_LUA.read_text()
    used = set(re.findall(r"\bR\.([A-Za-z_]\w*)", lua))
    doc = (BRIDGE_LUA.parent / "API_CALLS.md").read_text()
    documented = set(re.findall(r"^- `reaper\.(\w+)\(", doc, flags=re.M))
    assert used - documented == set(), f"undocumented API calls: {sorted(used - documented)}"
    assert documented - used == set(), f"documented but unused: {sorted(documented - used)}"


def test_json_roundtrip(b):
    M = b.M
    v = M.json.decode('{"a":[1,2.5,{"b":"x\\n\\u00e9\\ud83d\\ude00"}],"t":true,"f":false,"n":null,"e":1e3}')
    assert v["a"][1] == 1 and v["a"][2] == 2.5 and v["a"][3]["b"] == "x\né😀"
    assert v["t"] is True and v["f"] is False and v["n"] is None and v["e"] == 1000
    enc = json.loads(M.json.encode(b.lua.table_from({"s": 'q"\\\t\x01é', "n": 3, "x": 0.1})))
    assert enc == {"s": 'q"\\\t\x01é', "n": 3, "x": 0.1}
    with pytest.raises(Exception):
        M.json.decode('{"a":')
    with pytest.raises(Exception):
        M.json.decode('{"a":1} junk')


def test_reply_files_are_atomic_and_request_removed(b):
    b.tracks("Kick")
    b.ok("transport", {"action": "play"})
    assert list((b.spool / "in").iterdir()) == []
    assert not list((b.spool / "out").glob("*.tmp"))
    assert (b.spool / "heartbeat").read_text().isdigit()
    st = json.loads((b.spool / "state.json").read_text())
    assert st["state"]["transport"] == "playing" and abs(st["ts"] - time.time()) < 5


def test_bad_requests(b):
    assert b.err("nope")["code"] == "unknown_op"
    assert b.err("transport", {})["code"] == "bad_args"
    rid = b.send_raw("{not json")
    b.M.step()
    assert json.loads((b.spool / "out" / f"{rid}.json").read_text())["error"]["code"] == "bad_args"


def test_stale_and_duplicate_requests_not_run(b):
    b.tracks("Kick")
    old = {"id": "stale1", "op": "transport", "args": {"action": "play"}, "ts": time.time() - 100}
    (b.spool / "in" / f"{1:020d}-stale1.json").write_text(json.dumps(old))
    b.M.step()
    assert json.loads((b.spool / "out" / "stale1.json").read_text())["error"]["code"] == "timeout"
    assert b.state()["transport"] == "stopped"
    dup = {"id": "dup1", "op": "transport", "args": {"action": "play"}, "ts": time.time()}
    for n in (2, 3):
        (b.spool / "in" / f"{n:020d}-dup1.json").write_text(json.dumps(dup))
        b.M.step()
    b.ok("transport", {"action": "stop"})
    assert b.state()["transport"] == "stopped"


def test_every_protocol_op_has_a_lua_op(b):
    names = set(b.M.ops.keys())
    assert set(protocol.OPS) <= names, set(protocol.OPS) - names


def test_state_has_every_mock_key(b):
    b.tracks(("Drums", 1), ("Kick", -1), "Bass")
    mock = MockReaperClient().get_state()
    st = b.state()
    for k in ("project", "tracks", "transport", "metronome", "recording", "open_projects", "markers", "cursor"):
        assert k in st, k
    for k in ("guid", "index", "name", "depth", "armed", "muted", "soloed", "vol_db", "pan", "selected", "fx"):
        assert k in st["tracks"][0] and k in mock["tracks"][0]
    assert set(st["project"]) == set(mock["project"])
    assert st["recording"].keys() == mock["recording"].keys()
    assert [t["index"] for t in st["tracks"]] == [1, 2, 3]
    assert st["project"]["name"] == "Song" and st["project"]["path"].endswith("Song.RPP")


# ---------------- transport and tracks ----------------
def test_transport_actions(b):
    b.tracks("Kick")
    for act, want in (("play", "playing"), ("pause", "paused"), ("stop", "stopped"), ("record", "recording"),
                      ("stop", "stopped")):
        assert b.ok("transport", {"action": act})["transport"] == want
    b.ok("transport", {"action": "goto_end"})
    assert b.state()["cursor"] == 100
    b.ok("transport", {"action": "rewind"})
    assert b.state()["cursor"] == 0
    b.ok("transport", {"action": "toggle_loop"})
    assert b.state()["loop"] is True
    assert b.err("transport", {"action": "fly"})["code"] == "bad_args"


def test_record_when_already_recording_is_a_noop(b):
    b.tracks("Kick")
    b.ok("record_arm", {"guids": [b.state()["tracks"][0]["guid"]], "armed": True})
    b.ok("transport", {"action": "record"})
    b.ok("transport", {"action": "record"})
    assert len(b.R.projects[1].tracks[1]["items"]) == 1       # one item, not two


def test_volume_pan_state_and_clamps(b):
    b.tracks("Kick", "Snare")
    st = b.state()
    k, s = st["tracks"]
    b.ok("set_track_volume", {"tracks": [{"guid": k["guid"], "db": -6.0}, {"guid": s["guid"], "db": 200}]})
    b.ok("set_track_pan", {"tracks": [{"guid": k["guid"], "pan": -0.5}]})
    st = b.state()
    assert abs(by_name(st, "Kick")["vol_db"] + 6.0) < 0.01 and by_name(st, "Kick")["pan"] == -0.5
    assert abs(by_name(st, "Snare")["vol_db"] - 12.0) < 0.01          # clamped to +12
    b.ok("set_track_volume", {"tracks": [{"guid": k["guid"], "db": -150}]})
    assert by_name(b.state(), "Kick")["vol_db"] == -150
    assert b.err("set_track_volume", {"tracks": [{"guid": "{nope}", "db": 0}]})["code"] == "not_found"
    assert b.err("set_track_volume", {"tracks": [{"guid": k["guid"], "db": "loud"}]})["code"] == "bad_args"


def test_track_state_select_arm(b):
    b.tracks("Kick", "Snare", "Bass")
    g = {t["name"]: t["guid"] for t in b.state()["tracks"]}
    b.ok("set_track_state", {"guids": [g["Kick"], g["Snare"]], "state": "mute"})
    b.ok("set_track_state", {"guids": [g["Snare"]], "state": "solo"})
    b.ok("set_track_state", {"guids": [g["Kick"]], "state": "unmute"})
    st = b.state()
    assert not by_name(st, "Kick")["muted"] and by_name(st, "Snare")["muted"] and by_name(st, "Snare")["soloed"]
    assert b.err("set_track_state", {"guids": [g["Kick"]], "state": "explode"})["code"] == "bad_args"
    b.ok("record_arm", {"guids": [g["Kick"]], "armed": True, "input_monitor": True})
    b.ok("record_arm", {"guids": [g["Bass"]], "armed": True, "exclusive": True})
    st = b.state()
    assert [t["name"] for t in st["tracks"] if t["armed"]] == ["Bass"]
    b.ok("select_tracks", {"guids": [g["Kick"], g["Bass"]]})
    assert [t["name"] for t in b.state()["tracks"] if t["selected"]] == ["Kick", "Bass"]


def test_undo_block_per_write_but_not_for_undo_or_reads(b):
    b.tracks("Kick")
    g = b.state()["tracks"][0]["guid"]
    n0 = len(b.undo())
    b.ok("get_state")
    assert len(b.undo()) == n0
    b.ok("set_track_state", {"guids": [g], "state": "mute"}, label="Voice: mute kick")
    new = b.undo()[n0:]
    assert [x[0] for x in new] == ["begin", "end"] and new[1][1:] == ["Voice: mute kick", -1]
    n1 = len(b.undo())
    b.ok("edit_action", {"action": "undo"})
    assert len(b.undo()) == n1 and b.R.undone == 1
    b.ok("edit_action", {"action": "redo"})
    assert b.R.redone == 1
    assert b.R.ui_prevent == 0                                        # PreventUIRefresh balanced


def test_undo_with_nothing_to_undo(tmp_path):
    b = LuaBridge(tmp_path, nothing_to_undo=True)
    assert b.err("edit_action", {"action": "undo"})["code"] == "refused"


# ---------------- markers ----------------
def test_markers(b):
    b.tracks("Kick")
    b.ok("marker", {"action": "add", "name": "Verse", "position": "0:30"})
    b.ok("marker", {"action": "add", "name": "Chorus", "position": "90"})
    b.ok("marker", {"action": "add", "name": None, "position": None})   # at cursor (0)
    st = b.state()
    assert [(m["name"], m["pos"]) for m in st["markers"]] == [("Verse", 30), ("Chorus", 90), ("Marker 3", 0)]
    b.ok("marker", {"action": "next"})
    assert b.state()["cursor"] == 30
    b.ok("marker", {"action": "next"})
    assert b.state()["cursor"] == 90
    assert b.err("marker", {"action": "next"})["code"] == "not_found"
    b.ok("marker", {"action": "prev"})
    assert b.state()["cursor"] == 30
    b.ok("marker", {"action": "goto", "name": "chor"})
    assert b.state()["cursor"] == 90
    b.ok("marker", {"action": "rename", "name": "Outro", "position": "Chorus"})
    assert "Outro" in [m["name"] for m in b.state()["markers"]]
    b.ok("marker", {"action": "delete", "name": "Verse"})
    assert [m["name"] for m in b.state()["markers"]] == ["Outro", "Marker 3"]
    assert b.err("marker", {"action": "goto", "name": "Nope"})["code"] == "not_found"
    assert b.err("marker", {"action": "add", "position": "bar five"})["code"] == "bad_args"


# ---------------- FX ----------------
def test_list_installed_and_add_fx_positions(b):
    (kick,) = b.tracks("Kick")
    g = kick.guid
    assert b.ok("list_installed_fx")["fx"] == ["ReaEQ", "ReaComp", "Fancy EQ", "C6-SideChain Stereo", "C6-SideChain Mono", "Volume Adjustment"]
    assert b.ok("add_fx", {"guid": g, "fx": "ReaComp"})["fx_index"] == 0
    assert b.ok("add_fx", {"guid": g, "fx": "ReaEQ", "position": "start", "preset": "Default", "open_ui": True})["fx_index"] == 0
    assert b.ok("add_fx", {"guid": g, "fx": "Volume Adjustment", "position": "end"})["fx_index"] == 2
    assert b.state()["tracks"][0]["fx"] == ["ReaEQ", "ReaComp", "Volume Adjustment"]
    assert b.R.preset == "Default" and b.R.shown[2] == 3
    assert b.ok("add_fx", {"guid": g, "fx": "Compressor Thing".replace("Compressor Thing", "ReaComp"), "position": "before_eq"})["fx_index"] == 0
    assert b.err("add_fx", {"guid": g, "fx": "NoSuchPlugin"})["code"] == "not_found"
    assert b.err("add_fx", {"guid": "{x}", "fx": "ReaEQ"})["code"] == "not_found"
    lt = b.state()["last_touched"]
    assert lt["guid"] == g


def eq_view(b, t):
    return {p["name"]: p for p in b.ok("get_fx_params", {"guid": t.guid, "fx_index": 0})["params"]}


@pytest.mark.parametrize("opts", [{"reaeq_free_bands": 4}, {"reaeq_free_bands": 4, "no_cockos_format": True}])
def test_add_eq_band_uses_bandtype_named_config(tmp_path, opts):
    """ReaEQ has no Type/Enabled params: type and enable go through BANDTYPEn / BANDENABLEDn."""
    b = LuaBridge(tmp_path, **opts)
    (t,) = b.tracks("Bass")
    b.ok("add_fx", {"guid": t.guid, "fx": "ReaEQ"})
    r = b.ok("add_eq_band", {"guid": t.guid, "band_type": "highpass", "freq_hz": 80, "slope_db_oct": 12})
    assert r["band"] == 1 and r["fx_index"] == 0 and "not applied" in r["applied"]["slope"]
    fx = t.fx[1]
    assert fx.bands[1].type == 4 and fx.bands[1].enabled is True           # 4 = high pass
    p = eq_view(b, t)
    assert p["Enabled-Band 1"]["value"] == 1 and p["Type-Band 1"]["value"] == "highpass"
    assert abs(p["Freq-Band 1"]["value"] - 80) < 0.5 and p["Freq-Band 1"]["numeric"] is True
    assert p["Freq-Band 1"]["min"] == 20 and p["Freq-Band 1"]["max"] == 24000
    assert p["Enabled-Band 2"]["value"] == 0
    r2 = b.ok("add_eq_band", {"guid": t.guid, "band_type": "highshelf", "freq_hz": 8000, "gain_db": 2.5})
    assert r2["band"] == 2
    p2 = eq_view(b, t)
    assert p2["Type-Band 2"]["value"] == "highshelf" and abs(p2["Gain-Band 2"]["value"] - 2.5) < 0.05
    b.ok("add_eq_band", {"guid": t.guid, "band_type": "band", "freq_hz": 300, "gain_db": -3, "q": 2})
    b.ok("add_eq_band", {"guid": t.guid, "band_type": "notch", "freq_hz": 1000})
    assert b.err("add_eq_band", {"guid": t.guid, "band_type": "band"})["code"] == "no_free_band"


def test_add_eq_band_on_default_reaeq(b, tmp_path):
    """A fresh ReaEQ has all 4 bands enabled at 0 dB: add a 5th band, else reuse a flat one."""
    (t,) = b.tracks("Bass")
    b.ok("add_fx", {"guid": t.guid, "fx": "ReaEQ"})
    r = b.ok("add_eq_band", {"guid": t.guid, "band_type": "highpass", "freq_hz": 80})
    assert r["band"] == 1 and r["band_how"] == "reused" and t.fx[1].bands[1].type == 4
    (tmp_path / "x").mkdir()
    b2 = LuaBridge(tmp_path / "x", reaeq_can_add=True)
    (t2,) = b2.tracks("Bass")
    b2.ok("add_fx", {"guid": t2.guid, "fx": "ReaEQ"})
    r = b2.ok("add_eq_band", {"guid": t2.guid, "band_type": "highpass", "freq_hz": 80})
    assert r["band"] == 5 and r["band_how"] == "new" and t2.fx[1].bands[5].type == 4


def test_add_eq_band_errors(b):
    (t,) = b.tracks("Bass")
    assert b.err("add_eq_band", {"guid": t.guid, "band_type": "highpass"})["code"] == "not_found"   # no ReaEQ
    b.ok("add_fx", {"guid": t.guid, "fx": "ReaEQ"})
    e = b.err("add_eq_band", {"guid": t.guid, "band_type": "wobble"})
    assert e["code"] == "refused" and "notch" in e["message"]
    b.ok("add_fx", {"guid": t.guid, "fx": "ReaComp"})
    e = b.err("add_eq_band", {"guid": t.guid, "band_type": "highpass", "fx": "ReaComp"})
    assert e["code"] == "refused" and "not a ReaEQ" in e["message"]


# ---------------- step-6 failure: the bridge must never go quiet ----------------
def test_relaunch_restarts_instead_of_terminating(b):
    """set_action_options(1) alone = running the action again terminates the bridge (the step-6 cause)."""
    b.M.start(str(b.spool))
    assert b.R.action_options == 3
    log = (b.spool / "bridge.log").read_text()
    assert "start " in log
    b.R.atexit_fn()
    assert "exit (stopped)" in (b.spool / "bridge.log").read_text()
    assert not (b.spool / "heartbeat").exists()


def test_long_fx_list_keeps_heartbeat_fresh(tmp_path):
    """2334 installed plugins took 2.5 s in REAPER: the heartbeat must be rewritten during the scan."""
    b = LuaBridge(tmp_path, many_fx=2400)
    b.lua.execute("""
      local io_open = io.open
      reaper.hb_writes = 0
      io.open = function(p, m)
        if p:find('heartbeat.tmp', 1, true) then reaper.hb_writes = reaper.hb_writes + 1 end
        return io_open(p, m)
      end""")
    r = b.ok("list_installed_fx")
    assert len(r["fx"]) >= 2400 and b.R.hb_writes >= 10


def test_op_error_is_logged_and_replied(b):
    (t,) = b.tracks("Bass")
    b.lua.execute("reaper.TrackFX_AddByName = function() error('boom from REAPER') end")
    r = b.send("add_fx", {"guid": t.guid, "fx": "ReaEQ"})
    assert not r["ok"] and "boom from REAPER" in r["error"]["message"] and "add_fx" in r["error"]["message"]
    log = (b.spool / "bridge.log").read_text()
    assert "begin add_fx" in log and "ERROR in add_fx" in log and "boom from REAPER" in log
    assert b.undo()[-1][0] == "end"                                         # undo block still closed


def test_error_outside_handle_still_writes_a_reply(b):
    (t,) = b.tracks("Bass")
    b.lua.execute("local M = ...; M.handle = function() error('state broke') end", b.M)
    r = b.send("set_track_state", {"guids": [t.guid], "state": "mute"})
    assert r["ok"] is False and "state broke" in r["error"]["message"]
    assert "state broke" in (b.spool / "bridge.log").read_text()


def test_loop_survives_a_failing_step(b):
    b.M.start(str(b.spool))
    b.lua.execute("reaper.EnumerateFiles = function() error('disk gone') end")
    b.R.deferred[1]()                                                       # run one tick
    assert b.R.deferred[2] is not None                                           # rescheduled
    assert "ERROR in loop: " in (b.spool / "bridge.log").read_text()


def test_set_fx_param_in_display_units(b):
    (t,) = b.tracks("Bass")
    b.ok("add_fx", {"guid": t.guid, "fx": "ReaEQ"})
    r = b.ok("set_fx_param", {"guid": t.guid, "fx_index": 0, "param": "Freq-Band 3", "value": 440})
    assert abs(float(r["display"]) - 440) < 1
    r = b.ok("set_fx_param", {"guid": t.guid, "fx_index": 0, "param": "Gain-Band 3", "value": -99})  # clamped
    assert float(r["display"]) == -24
    assert b.ok("set_fx_param", {"guid": t.guid, "fx_index": 0, "param": "Enabled-Band 3", "value": 0})["display"] == "Off"
    assert t.fx[1].bands[3].enabled is False                                # via BANDENABLED2
    assert b.err("set_fx_param", {"guid": t.guid, "fx_index": 0, "param": "Nope", "value": 1})["code"] == "not_found"
    assert b.err("set_fx_param", {"guid": t.guid, "fx_index": 5, "param": "Freq-Band 1", "value": 1})["code"] == "not_found"
    assert b.err("set_fx_param", {"guid": t.guid, "fx_index": 0, "param": "Freq-Band 1", "value": "x"})["code"] == "bad_args"
    lp = b.ok("get_fx_params", {"guid": t.guid, "fx_index": 0})
    assert lp["name"] == "ReaEQ" and len(lp["params"]) == 20


# ---------------- recording ----------------
def arm_and_record(b, names=("Kick", "Snare")):
    ts = b.tracks(*names, "Bass")
    b.ok("record_arm", {"guids": [t.guid for t in ts[:-1]], "armed": True})
    b.ok("record_control", {"action": "start"})
    b.M.step()
    return ts


def test_record_stop_tracks_last_take_and_delete(b):
    ts = arm_and_record(b)
    st = b.state()
    assert st["transport"] == "recording" and st["recording"]["active"] is True
    b.ok("record_control", {"action": "stop_save"})
    st = b.state()
    assert st["transport"] == "stopped" and st["last_take"]["tracks"] == [ts[0].guid, ts[1].guid]
    assert b.ok("delete_last_recording", {"redo": False})
    assert all(len(t["items"]) == 0 for t in ts) and b.R.deleted_items == 2
    assert b.state().get("last_take") is None
    assert b.err("delete_last_recording", {"redo": False})["code"] == "not_found"


def test_delete_last_recording_with_redo_restarts(b):
    arm_and_record(b)
    b.ok("record_control", {"action": "stop_save"})
    b.ok("delete_last_recording", {"redo": True})
    assert b.state()["transport"] == "recording"


def test_delete_last_recording_while_recording_uses_resolved_action(b):
    ts = arm_and_record(b)
    b.ok("delete_last_recording", {"redo": False})
    assert ["Main_OnCommand", 40668] in b.calls()
    assert b.state()["transport"] == "stopped" and b.state().get("last_take") is None


def test_delete_scope_last_take_needs_selection(b):
    ts = arm_and_record(b)
    b.ok("record_control", {"action": "stop_save"})
    assert b.err("delete_last_recording", {"redo": False, "scope": "last_take"})["code"] == "bad_args"
    b.ok("select_tracks", {"guids": [ts[0].guid]})
    b.ok("delete_last_recording", {"redo": False, "scope": "last_take"})
    assert len(ts[0]["items"]) == 0 and len(ts[1]["items"]) == 1


def test_stop_discard_and_missing_action(tmp_path):
    b = LuaBridge(tmp_path)
    arm_and_record(b)
    b.ok("record_control", {"action": "stop_discard"})
    assert b.state()["transport"] == "stopped" and b.state().get("last_take") is None
    (tmp_path / "x").mkdir()
    b2 = LuaBridge(tmp_path / "x", no_actions=True)
    arm_and_record(b2)
    e = b2.err("record_control", {"action": "stop_discard"})
    assert e["code"] == "refused" and "not found" in e["message"]
    assert b2.err("delete_last_recording", {"redo": False})["code"] == "refused"
    assert {"metronome", "mixer_toggle", "new_tab", "render_last", "stop_delete", "stop_save", "trim_env_toggle", "vol_env_toggle"} <= set(b2.state()["bridge"]["unresolved_actions"])


def test_metronome_idempotent(b):
    b.tracks("Kick")
    assert b.state()["metronome"] is False
    assert b.ok("set_metronome", {"on": True})["on"] is True
    assert b.ok("set_metronome", {"on": True})["on"] is True
    assert b.calls().count(["Main_OnCommand", 40364]) == 1
    assert b.state()["metronome"] is True
    assert b.ok("set_metronome", {"on": False})["on"] is False


# ---------------- files ----------------
def test_file_exists_save_as_and_template(b, tmp_path):
    b.tracks("Kick")
    target = tmp_path / "out" / "Song_2026-12-17.RPP"
    assert b.ok("file_exists", {"kind": "project", "name": str(target)})["exists"] is False
    assert b.err("save_as", {"path": str(target.with_suffix(".txt"))})["code"] == "bad_args"
    assert b.ok("save_as", {"path": str(target)})["path"] == str(target)
    assert target.exists() and b.state()["project"]["path"] == str(target)
    assert b.err("save_as", {"path": str(target)})["code"] == "exists"      # never overwrite
    copy = tmp_path / "copy.RPP"
    b.ok("save_as", {"path": str(copy), "copy_only": True})
    assert b.state()["project"]["path"] == str(target)                       # path unchanged for a copy
    opts = {c[1]: c[2] for c in b.calls() if c[0] == "Main_SaveProjectEx"}
    assert opts.get(str(target)) == 8 and opts.get(str(copy)) == 0

    assert b.ok("file_exists", {"kind": "template", "name": "My/Song"})["exists"] is False
    r = b.ok("save_template", {"name": "My/Song"})
    assert Path(r["path"]).parent == b.resource / "ProjectTemplates" and Path(r["path"]).name == "My_Song.RPP"
    assert b.ok("file_exists", {"kind": "template", "name": "My/Song"})["exists"] is True
    assert b.err("save_template", {"name": "My/Song"})["code"] == "exists"
    assert b.ok("save_template", {"name": "My/Song", "overwrite": True})
    assert b.err("file_exists", {"kind": "other", "name": "x"})["code"] == "bad_args"


# ---------------- cross-project copy ----------------
def two_projects(b):
    src = b.tracks("Kick In", "Snare")
    other = b.R.add_open_project("/Projects/MixB/MixB.RPP")
    d_kick = b.R.add_track("Kick", 0, other)
    d_snare = b.R.add_track("Snare", 0, other)
    b.R.add_fx_direct(src[0], "ReaEQ")
    b.R.add_fx_direct(src[0], "ReaComp")
    b.R.add_fx_direct(src[1], "ReaGate")
    return src, other, (d_kick, d_snare)


def test_open_projects_in_state_and_copy_fx(b):
    src, other, (dk, ds) = two_projects(b)
    st = b.state()
    assert len(st["open_projects"]) == 1
    op = st["open_projects"][0]
    assert op["guid"] == "proj:/Projects/MixB/MixB.RPP" and op["name"] == "MixB"
    assert [t["name"] for t in op["tracks"]] == ["Kick", "Snare"] and "path" in op
    assert b.ok("list_open_projects")["projects"][0]["guid"] == op["guid"]
    r = b.ok("copy_fx", {"target_project": op["guid"], "pairs": [{"src": src[0].guid, "dst": dk.guid},
                                                                 {"src": src[1].guid, "dst": ds.guid}]})
    assert r["fx_copied"] == 3 and r["via_chunk"] == 0
    assert fxs(dk) == ["ReaEQ", "ReaComp"] and fxs(ds) == ["ReaGate"]
    assert [t["fx"] for t in b.state()["open_projects"][0]["tracks"]] == [["ReaEQ", "ReaComp"], ["ReaGate"]]
    assert len(src[0].fx) == 2                                              # source untouched
    r = b.ok("copy_fx", {"target_project": op["guid"], "pairs": [{"src": src[1].guid, "dst": dk.guid}],
                         "replace_existing": True})
    assert fxs(dk) == ["ReaGate"]
    assert b.err("copy_fx", {"target_project": "proj:/nope.RPP", "pairs": []})["code"] == "not_found"
    assert b.err("copy_fx", {"target_project": op["guid"], "pairs": [{"src": "{x}", "dst": dk.guid}]})["code"] == "not_found"


def test_copy_fx_falls_back_to_track_chunks(tmp_path):
    b = LuaBridge(tmp_path, no_cross_project_copy=True)
    src, other, (dk, ds) = two_projects(b)
    guid = b.state()["open_projects"][0]["guid"]
    r = b.ok("copy_fx", {"target_project": guid, "pairs": [{"src": src[0].guid, "dst": dk.guid}]})
    assert r["via_chunk"] == 1 and fxs(dk) == ["ReaEQ", "ReaComp"]
    # destination already has FX and the API route failed: refuse instead of guessing a merge
    e = b.err("copy_fx", {"target_project": guid, "pairs": [{"src": src[0].guid, "dst": dk.guid}]})
    assert e["code"] == "refused" and len(dk.fx) == 2


def test_fxchain_chunk_helpers(b):
    i = b.M._internal
    chunk = 'NAME x\n<FXCHAIN\nSHOW 0\n<VST "A"\nxyz\n>\n>\n<ITEM\nPOSITION 1\n>\n'
    assert i.fxchain_block(chunk) == '<FXCHAIN\nSHOW 0\n<VST "A"\nxyz\n>\n>'
    out = i.replace_fxchain('NAME y\n<ITEM\nPOSITION 2\n>\n', '<FXCHAIN\n>')
    assert out.index("<FXCHAIN") < out.index("<ITEM")
    out2 = i.replace_fxchain('NAME y\n<FXCHAIN\nold\n>\nREC 0\n', '<FXCHAIN\nnew\n>')
    assert "old" not in out2 and "new" in out2 and out2.index("new") < out2.index("REC 0")
    assert i.fxchain_block("NAME x\n") is None


def test_open_project_in_tab(b):
    b.tracks("Kick")
    p = b.tmp / "Other.RPP"
    assert b.err("open_project_in_tab", {"path": str(p)})["code"] == "not_found"
    p.write_text("x")
    r = b.ok("open_project_in_tab", {"path": str(p)})
    assert r["path"] == str(p) and b.R.opened == "noprompt:" + str(p)
    assert b.err("open_project_in_tab", {"path": "/etc/passwd"})["code"] == "bad_args"


# ---------------- organize ----------------
def test_apply_organization_reorders_inserts_folder_sets_depth_and_color(b):
    ts = b.tracks("Bass", "Kick", "Snare", "Keys")
    g = {t.props.P_NAME: t.guid for t in ts}
    order = [{"new_folder": "Drums", "depth": 1, "color": 0x1F77B4},
             {"guid": g["Kick"], "depth": 0}, {"guid": g["Snare"], "depth": -1},
             {"guid": g["Bass"], "depth": 0}, {"guid": g["Keys"], "depth": 0}]
    assert b.ok("apply_organization", {"order": order})["tracks"] == 5
    st = b.state()
    assert [(t["name"], t["depth"]) for t in st["tracks"]] == [("Drums", 1), ("Kick", 0), ("Snare", -1), ("Bass", 0), ("Keys", 0)]
    assert st["tracks"][0]["color"] == 0x1F77B4 and st["tracks"][1]["color"] == 0
    assert not any(t["selected"] for t in st["tracks"])


def test_apply_organization_validates_before_touching_anything(b):
    ts = b.tracks("A", "B")
    g = [t.guid for t in ts]
    before = [t["name"] for t in b.state()["tracks"]]
    assert b.err("apply_organization", {"order": [{"guid": g[0], "depth": 0}]})["code"] == "bad_args"      # missing B
    assert b.err("apply_organization", {"order": [{"guid": g[0]}, {"guid": g[0]}, {"guid": g[1]}]})["code"] == "bad_args"
    assert b.err("apply_organization", {"order": [{"guid": "{x}"}, {"guid": g[1]}]})["code"] == "not_found"
    assert b.err("apply_organization", {"order": [{"depth": 1}, {"guid": g[0]}, {"guid": g[1]}]})["code"] == "bad_args"
    assert [t["name"] for t in b.state()["tracks"]] == before


# ---------------- edits ----------------
def test_edit_actions(b):
    ts = b.tracks("A", "B")
    b.ok("edit_action", {"action": "select_all"})
    assert all(t["selected"] for t in b.state()["tracks"])
    b.ok("edit_action", {"action": "unselect_all"})
    assert not any(t["selected"] for t in b.state()["tracks"])
    b.ok("edit_action", {"action": "save"})
    assert b.R.saved_plain
    assert b.err("edit_action", {"action": "delete_selection"})["code"] == "refused"
    assert b.err("edit_action", {"action": "split"})["code"] == "refused"
    assert b.err("edit_action", {"action": "bogus"})["code"] == "bad_args"


def test_helpers(b):
    i = b.M._internal
    assert i.clean_fx_name("VST: ReaEQ (Cockos)") == "ReaEQ"
    assert i.clean_fx_name("VST3i: Serum (Xfer Records)") == "Serum"
    assert i.clean_fx_name("JS: Volume Adjustment") == "Volume Adjustment"
    assert i.clean_fx_name("Foo: Bar") == "Foo: Bar"
    assert i.parse_display("1000.0") == 1000 and i.parse_display("-12.5 dB") == -12.5
    assert i.parse_display("1.5k") == 1500 and i.parse_display("-inf dB") is None and i.parse_display("Off") is None
    assert i.parse_position("1:05") == 65 and i.parse_position("1:01:01") == 3661 and i.parse_position("x") is None


def test_undefined_globals_are_errors(b):
    """The harness turns undefined globals into errors, so a typo in the script cannot pass silently."""
    with pytest.raises(Exception, match="undefined global"):
        b.lua.eval("some_typo_name")


def test_split_and_delete_selected_items(b):
    ts = arm_and_record(b)
    b.ok("record_control", {"action": "stop_save"})
    item = ts[0]["items"][1]
    item["selected"] = True
    b.R.projects[1]["cursor"] = 2.0                                   # inside the 5 s item
    b.ok("edit_action", {"action": "split"})
    assert b.R.splits == 1
    b.ok("edit_action", {"action": "delete_selection"})
    assert len(ts[0]["items"]) == 0 and len(ts[1]["items"]) == 1      # only the selected item went


def test_require_project_is_checked_inside_reaper(tmp_path):
    from lua_harness import LuaBridge
    b = LuaBridge(tmp_path)
    name = b.state()["project"]["name"]
    r = b.send("set_metronome", {"on": True}, require_project=["voice-test"])
    assert not r["ok"] and r["error"]["code"] == "wrong_project"
    assert b.state()["metronome"] is False                                  # nothing ran
    assert b.send("set_metronome", {"on": True}, require_project=[name[:3]])["ok"]
