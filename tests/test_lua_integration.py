"""Toolbox -> SpoolClient -> Lua bridge (under lupa) -> fake REAPER. End to end except real REAPER."""
from datetime import date

import pytest

pytest.importorskip("lupa")
from lua_harness import LuaBridge  # noqa: E402

from reaper_voice.agent.tools import Toolbox  # noqa: E402
from reaper_voice.config import Settings  # noqa: E402
from reaper_voice.reaper_bridge.spool import SpoolClient  # noqa: E402

DRUMS = ["Kick In", "Kick Out", "Snare Top", "Tom 1", "OH L", "OH R"]


@pytest.fixture
def rig(tmp_path):
    b = LuaBridge(tmp_path, path=str(tmp_path / "Song.RPP"))
    b.tracks(*DRUMS, "Bass DI", "Gtr L", "Keys", "Lead Vox")
    b.M.step()                                     # first tick writes heartbeat and state
    client = SpoolClient(b.spool, sleep=lambda s: b.M.step(), timeout=2.0)
    box = Toolbox(client, Settings(gain_method="fader"), today=lambda: date(2026, 12, 17))
    return b, box


def tr(b, name):
    return next(t for t in b.state()["tracks"] if t["name"] == name)


def test_mute_volume_pan_marker_transport(rig):
    b, box = rig
    assert box.run("set_track_state", {"track": "Keys", "state": "mute"})["ok"]
    assert tr(b, "Keys")["muted"]
    assert box.run("set_track_volume_db", {"track": "Keys", "db": -3.0})["ok"]
    assert abs(tr(b, "Keys")["vol_db"] + 3.0) < 0.01
    assert box.run("set_track_volume_db", {"track": "Keys", "db": 0.5, "mode": "relative"})["ok"]
    assert abs(tr(b, "Keys")["vol_db"] + 2.5) < 0.01
    assert box.run("set_track_pan", {"track": "Keys", "pan": -0.25})["ok"]
    assert tr(b, "Keys")["pan"] == -0.25
    assert box.run("manage_marker", {"action": "add", "name": "Verse"})["ok"]
    assert b.state()["markers"][0]["name"] == "Verse"
    assert box.run("transport_control", {"action": "play"})["ok"]
    assert b.state()["transport"] == "playing"
    assert box.run("transport_control", {"action": "stop"})["ok"]
    assert box.run("set_metronome", {"state": "on"})["ok"]
    assert b.state()["metronome"] is True
    assert box.run("set_metronome", {"state": "on"})["changed"] is False       # idempotent, decided from state


def test_add_fx_and_high_pass(rig):
    b, box = rig
    r = box.run("add_eq_band", {"track": "Bass DI", "band_type": "highpass"})
    assert r["ok"], r
    assert tr(b, "Bass DI")["fx"] == ["ReaEQ"]
    assert abs(r["freq_hz"] - 80) < 0.01
    r = box.run("set_fx_param", {"track": "Bass DI", "fx": "reaeq", "param": "freq band 1", "value": -0.10,
                                 "mode": "relative", "unit": "percent"})
    assert r["ok"], r
    assert 70 < r["new"] < 74 and abs(r["old"] - 80) < 0.5            # 80 Hz down 10%, in display units


def test_record_delete_and_redo_with_confirm(rig):
    b, box = rig
    assert box.run("record_arm", {"targets": ["Kick In", "Snare Top"]})["ok"]
    assert box.run("transport_control", {"action": "record"})["ok"]
    b.M.step()
    assert b.state()["transport"] == "recording"
    assert box.run("transport_control", {"action": "stop"})["ok"]
    take = b.state()["last_take"]
    assert len(take["tracks"]) == 2
    r = box.run("delete_last_recording", {"redo": True})
    assert r["needs"] == "confirm"
    assert box.run("confirm_pending", {"answer": "yes"})["ok"]
    assert b.state()["transport"] == "recording"
    assert b.R.deleted_items == 2


def test_save_as_dated_and_template(rig, tmp_path):
    b, box = rig
    r = box.run("save_project_as", {})
    assert r["ok"], r
    assert (tmp_path / "Song_2026-12-17.RPP").exists()
    assert box.run("save_project_as", {})["path"].endswith("Song_2026-12-17_2.RPP")      # collision gets _2
    t = box.run("save_project_template", {"name": "Band Start"})
    assert t["ok"] and (b.resource / "ProjectTemplates" / "Band Start.RPP").exists()
    assert box.run("save_project_template", {"name": "Band Start"})["needs"] == "name"


def test_organize_and_undo_label(rig):
    b, box = rig
    r = box.run("organize_tracks", {})
    assert r["needs"] == "confirm"
    assert box.run("confirm_pending", {"answer": "yes"})["ok"]
    names = [t["name"] for t in b.state()["tracks"]]
    assert names[0] == "Drums" and len(names) == 11 and names[1:7] == DRUMS
    drums = next(t for t in b.state()["tracks"] if t["name"] == "Drums")
    assert drums["depth"] == 1 and drums["color"] == 0x1F77B4
    ends = [u for u in b.undo() if u[0] == "end"]
    assert ends[-1][1] == "Voice: organize tracks"


def test_cross_project_copy(rig):
    b, box = rig
    other = b.R.add_open_project("/Projects/MixB/MixB.RPP")
    for n in ("Kick", "Snare", "Bass"):
        b.R.add_track(n, 0, other)
    box.run("add_fx", {"track": "Kick In", "fx_name": "ReaComp"})
    box.run("add_fx", {"track": "Bass DI", "fx_name": "ReaEQ"})
    plan = box.run("plan_fx_copy", {"target": "MixB"})
    assert plan["needs"] == "confirm", plan
    assert box.run("confirm_pending", {"answer": "yes"})["ok"]
    names = {t["name"]: t["fx"] for t in b.state()["open_projects"][0]["tracks"]}
    assert names["Kick"] == ["ReaComp"] and names["Bass"] == ["ReaEQ"] and names["Snare"] == []


def test_bridge_stopped_gives_clear_offline_error(rig, tmp_path):
    b, box = rig
    (b.spool / "heartbeat").unlink()
    r = box.run("set_track_state", {"track": "Keys", "state": "mute"})
    assert not r["ok"] and "REAPER bridge is not running" in r["summary"]


def test_alias_param_names_resolve_against_live_reaeq(rig):
    """'high pass freq' is an alias in the repo data/fx_defaults.toml: Python finds the band by its Type value."""
    b, box = rig
    box.run("add_eq_band", {"track": "Bass DI", "band_type": "highpass"})
    box.run("add_eq_band", {"track": "Bass DI", "band_type": "lowpass", "freq_hz": 12000})
    r = box.run("set_fx_param", {"track": "Bass DI", "fx": "ReaEQ", "param": "low pass freq", "value": 9000})
    assert r["ok"] and r["param"] == "Freq-Band 2" and abs(r["new"] - 9000) < 20, r
    r = box.run("set_fx_param", {"track": "Bass DI", "fx": "ReaEQ", "param": "hpf", "value": 100})
    assert r["ok"] and r["param"] == "Freq-Band 1", r


def test_smoke_script_runs_all_ten_steps(rig, tmp_path):
    from reaper_voice.reaper_bridge import smoke
    b, box = rig
    out = []
    items = smoke.steps("Kick In", "Snare Top", "Bass DI", "Keys")
    res = smoke.run(box, items, ask=lambda prompt: "", out=out.append, sleep=lambda s: b.M.step())
    assert [ok for _, ok in res] == [True] * 10, (res, out)
    assert (tmp_path / "Song_2026-12-17.RPP").exists() or list(tmp_path.glob("Song_*.RPP"))
    assert tr(b, "Keys")["muted"] and b.state()["metronome"] is True and b.state()["markers"][0]["name"] == "verse"
    assert b.state().get("last_take") is None                           # step 9 deleted it


# ---------------- unsaved project (FIX_STEP8_10.md) ----------------
@pytest.fixture
def unsaved(tmp_path):
    b = LuaBridge(tmp_path, path="")
    b.tracks("Kick", "Snare")
    b.M.step()
    (b.resource / "reaper.ini").write_text(f"[REAPER]\nfoo=1\ndefsavepath={tmp_path / 'Projects'}\n")
    client = SpoolClient(b.spool, sleep=lambda s: b.M.step(), timeout=2.0)
    box = Toolbox(client, Settings(), today=lambda: date(2026, 12, 17))
    return b, box


def test_record_refused_on_unsaved_project_and_never_called(unsaved):
    b, box = unsaved
    r = box.run("transport_control", {"action": "record"})
    assert not r["ok"] and r["needs"] == "save_project" and "no file yet" in r["summary"]
    assert b.err("transport", {"action": "record"})["code"] == "needs_save"
    assert b.err("record_control", {"action": "start"})["code"] == "needs_save"
    assert b.err("delete_last_recording", {"redo": True})["code"] in ("needs_save", "not_found")
    assert b.state()["transport"] != "recording"


def test_unsaved_save_uses_reaper_default_folder_and_never_overwrites(unsaved, tmp_path):
    b, box = unsaved
    r = box.run("save_project_as", {})
    assert r["ok"], r
    first = tmp_path / "Projects" / "Untitled_2026-12-17.RPP"
    assert first.exists() and r["path"] == str(first)
    r2 = box.run("save_project_as", {})
    assert r2["path"].endswith("Untitled_2026-12-17_2.RPP")
    assert first.read_text() == "<REAPER_PROJECT>"


def test_unsaved_save_name_is_sanitized(unsaved, tmp_path):
    b, box = unsaved
    r = box.run("save_project_as", {"name": "my/song: v1?.RPP"})
    assert r["ok"] and r["path"] == str(tmp_path / "Projects" / "my_song_ v1_.RPP")


def test_unsaved_save_without_ini_falls_back_to_home(unsaved):
    b, box = unsaved
    (b.resource / "reaper.ini").unlink()
    d = b.ok("default_project_dir", {})
    assert d["dir"].endswith("/Documents/REAPER Media") and "fallback" in d["source"]


def test_unsaved_save_config_folder_wins(unsaved, tmp_path):
    b, box = unsaved
    box.cfg.default_project_dir = str(tmp_path / "Mine")
    r = box.run("save_project_as", {})
    assert r["path"] == str(tmp_path / "Mine" / "Untitled_2026-12-17.RPP")


def test_saved_project_still_records(rig):
    b, box = rig
    assert box.run("transport_control", {"action": "record"})["ok"]
    assert b.state()["transport"] == "recording"


# ---------------- relative-path project and prompting stop (FIX_STEP8_10_B.md) ----------------
def test_relative_path_project_counts_as_unsaved_and_save_fixes_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)                                         # a stray relative file would land here
    b = LuaBridge(tmp_path, path="_2026-12-17.RPP")
    b.tracks("Kick")
    b.M.step()
    (b.resource / "reaper.ini").write_text(f"[REAPER]\ndefsavepath={tmp_path / 'Projects'}\n")
    client = SpoolClient(b.spool, sleep=lambda s: b.M.step(), timeout=2.0)
    box = Toolbox(client, Settings(), today=lambda: date(2026, 12, 17))
    assert b.state()["project"]["saved"] is False
    r = box.run("transport_control", {"action": "record"})
    assert not r["ok"] and r["needs"] == "save_project"
    assert b.err("record_control", {"action": "start"})["code"] == "needs_save"
    r = box.run("save_project_as", {})
    target = tmp_path / "Projects" / "Untitled_2026-12-17.RPP"
    assert r["ok"] and r["path"] == str(target) and str(target) in r["summary"], r
    assert target.exists() and b.state()["project"]["path"] == str(target) and b.state()["project"]["saved"]


def test_save_as_rejects_relative_path_and_never_renames(tmp_path):
    b = LuaBridge(tmp_path, path="")
    b.M.step()
    e = b.err("save_as", {"path": "_2026-12-17.RPP"})
    assert e["code"] == "bad_args" and "absolute" in e["message"]
    assert b.state()["project"]["path"] == ""
    missing = tmp_path / "x" / "y.RPP"                                  # folder is created, so this saves
    assert b.ok("save_as", {"path": str(missing)})["path"] == str(missing)


def test_stop_while_recording_uses_save_all_media_never_prompting(tmp_path):
    b = LuaBridge(tmp_path, path=str(tmp_path / "Song.RPP"), prompt_on_stop=True)
    b.tracks("Kick")
    b.M.step()
    b.ok("record_arm", {"guids": [t["guid"] for t in b.state()["tracks"]], "armed": True})
    b.ok("transport", {"action": "record"})
    assert b.state()["transport"] == "recording"
    b.ok("transport", {"action": "stop"})                               # CSurf_OnStop would raise in the fake
    assert b.state()["transport"] == "stopped"
    assert ["Main_OnCommand", 40667] in b.calls()
    b.ok("transport", {"action": "record"})
    b.ok("record_control", {"action": "stop_save"})
    assert b.state()["transport"] == "stopped"
    assert b.state()["bridge"]["unresolved_actions"] == []


def test_relative_volume_defaults_to_a_trim_and_leaves_fader_and_automation_alone(rig):
    b, _ = rig
    client = SpoolClient(b.spool, sleep=lambda s: b.M.step(), timeout=2.0)
    box = Toolbox(client, Settings(), today=lambda: date(2026, 12, 17))
    r = box.run("adjust_volume_db", {"targets": ["Keys", "Lead Vox"], "delta_db": -3})
    assert r["ok"] and "Trim Volume" in r["summary"] and "not touched" in r["summary"], r
    ids = [t["guid"] for t in b.state()["tracks"] if t["name"] in ("Keys", "Lead Vox")]
    info = b.ok("trim_info", {"guids": ids})["tracks"]
    assert [t["trim_env_db"] for t in info] == [-3.0, -3.0] and all(abs(t["fader_db"]) < 1e-6 for t in info)
