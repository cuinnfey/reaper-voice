"""Batch 3 part C in the bridge: item nudge and fades, master, cue mix, templates and tabs, freeze (fake REAPER)."""
import pytest

from lua_harness import LuaBridge

pytest.importorskip("lupa")


def setup(tmp_path, n_items=2, **opts):
    b = LuaBridge(tmp_path, **opts)
    b.tracks("Kick", "Snare", "Bass")
    gs = [t["guid"] for t in b.state()["tracks"]]
    items = []
    for tr in list(b.R.projects[1].tracks.values())[:n_items]:
        b.R.add_item(tr)
        items.append(tr["items"][1])
    return b, gs, items


def pos(it):
    return it.pos


def test_nudge_units(tmp_path):
    b, gs, (k, s) = setup(tmp_path)
    k.pos = s.pos = 10.0
    assert b.ok("items_edit", {"action": "nudge", "guids": [gs[0]], "amount": 10, "unit": "ms"})["changed"] == 1
    assert pos(k) == pytest.approx(10.01) and pos(s) == 10.0                      # only the named track
    b.ok("items_edit", {"action": "nudge", "guids": [gs[0]], "amount": -1, "unit": "bars"})
    assert pos(k) == pytest.approx(10.01 - 2.0)                                    # 4/4 at 120: a bar is 2 s
    b.ok("items_edit", {"action": "nudge", "guids": [gs[0]], "amount": 480, "unit": "samples"})
    assert pos(k) == pytest.approx(10.01 - 2.0 + 0.01)
    assert b.err("items_edit", {"action": "nudge", "guids": [gs[0]], "amount": 1, "unit": "furlongs"})["code"] == "bad_args"


def test_locked_items_are_skipped_and_counted(tmp_path):
    b, gs, (k, s) = setup(tmp_path)
    b.R.SetMediaItemInfo_Value(k, "C_LOCK", 1)
    r = b.ok("items_edit", {"action": "nudge", "guids": [gs[0], gs[1]], "amount": 5, "unit": "ms"})
    assert (r["changed"], r["locked"]) == (1, 1)


def test_no_items_selected_is_refused(tmp_path):
    b, _, _ = setup(tmp_path)
    assert b.err("items_edit", {"action": "fade", "fade_in": 10})["message"] == "no items selected"


def test_fades_and_crossfade(tmp_path):
    b, gs, (k, s) = setup(tmp_path)
    b.ok("items_edit", {"action": "fade", "guids": [gs[0]], "fade_in": 20, "fade_out": 50})
    assert k.props["D_FADEINLEN"] == pytest.approx(0.02) and k.props["D_FADEOUTLEN"] == pytest.approx(0.05)
    tr = list(b.R.projects[1].tracks.values())[0]
    b.R.add_item(tr)
    two = tr["items"][2]
    k.pos, k.len, two.pos, two.len = 0.0, 5.0, 4.5, 5.0
    r = b.ok("items_edit", {"action": "crossfade", "guids": [gs[0]]})
    assert r["changed"] == 1 and k.props["D_FADEOUTLEN"] == pytest.approx(0.5) and two.props["D_FADEINLEN"] == pytest.approx(0.5)
    two.pos = 6.0
    assert b.err("items_edit", {"action": "crossfade", "guids": [gs[0]]})["message"] == "no overlapping items"


def test_master_read_set_mute(tmp_path):
    b, _, _ = setup(tmp_path, master_peak=-250)
    assert b.ok("master_info") == {"volume_db": 0, "muted": False, "peak_db": -2.5}
    assert b.ok("master", {"action": "volume", "db": -3})["volume_db"] == pytest.approx(-3, abs=0.01)
    assert b.ok("master", {"action": "mute", "mute": True})["muted"] is True
    assert b.ok("master", {"action": "mute", "mute": False})["muted"] is False
    assert b.err("master", {"action": "volume"})["code"] == "bad_args"


def test_master_silence_has_no_peak(tmp_path):
    b, _, _ = setup(tmp_path)
    assert b.ok("master_info").get("peak_db") is None


def test_cue_mix_is_prefader_and_off_the_master(tmp_path):
    b, gs, _ = setup(tmp_path)
    r = b.ok("cue_mix", {"name": "Drummer", "sources": [gs[0], gs[1]], "level_db": -6, "hw_out": 2})
    assert r["name"] == "Drummer" and r["sources"] == 2 and r["hw_out"] == "Out 3 / Out 4" and r["pre_fader"] is True
    bus = list(b.R.projects[1].tracks.values())[-1]
    assert bus.props.B_MAINSEND == 0
    kick = list(b.R.projects[1].tracks.values())[0]
    assert kick["sends"][1].I_SENDMODE == 3 and kick["sends"][1].D_VOL == pytest.approx(0.5012, abs=0.001)
    assert b.err("cue_mix", {"name": "x", "sources": [gs[0]], "hw_out": 9})["message"] == "The device has 8 outputs"
    assert b.ok("output_info")["count"] == 8


def test_templates_open_in_a_new_tab_and_never_the_current_one(tmp_path):
    b, _, _ = setup(tmp_path)
    for sub, f in (("ProjectTemplates", "Tracking.RPP"), ("TrackTemplates", "Drums.RTrackTemplate")):
        (b.resource / sub).mkdir()
        (b.resource / sub / f).write_text("x")
    assert b.ok("list_templates") == {"project": ["Tracking"], "track": ["Drums"]}
    n = len(b.R.projects)
    r = b.ok("template_open", {"kind": "project", "name": "Tracking"})
    assert r["tab"] is True and len(b.R.projects) == n + 1 and b.R.opened.startswith("template:")
    assert b.err("template_open", {"kind": "project", "name": "Nope"})["code"] == "not_found"
    assert b.ok("template_open", {"kind": "track", "name": "Drums"})["path"].endswith("Drums.RTrackTemplate")


def test_project_tab_switch(tmp_path):
    b, _, _ = setup(tmp_path)
    assert b.err("project_tab", {"action": "next"})["code"] == "refused"
    b.ok("add_fx", {"guid": b.state()["tracks"][0]["guid"], "fx": "ReaEQ", "fx_window": "never"})
    b.R.Main_OnCommand(40859, 0)
    r = b.ok("project_tab", {"action": "prev"})
    assert r["index"] == 1 and r["count"] == 2
    assert b.ok("project_tab", {"index": 2})["index"] == 2
    assert b.err("project_tab", {"index": 5})["code"] == "bad_args"


def test_freeze_answers_first_and_runs_on_the_next_step(tmp_path):
    b, gs, _ = setup(tmp_path)
    r = b.ok("freeze_start", {"guids": [gs[0], gs[1]], "mode": "stereo"})
    assert r["started"] is True
    assert getattr(b.R, "freeze_calls", None) is None                           # nothing ran inside the answer
    assert b.ok("freeze_status")["state"] in ("queued", "done")
    b.M.step()
    b.M.step()
    st = b.ok("freeze_status")
    assert st["state"] == "done" and st["tracks"] == 2
    calls = list(b.R.freeze_calls.values())
    assert [c[1] for c in calls] == [41223] and calls[0][2] == "Kick,Snare"
    assert b.err("freeze_start", {"guids": [gs[0]], "mode": "weird"})["code"] == "bad_args"


def test_freeze_refused_while_playing(tmp_path):
    b, gs, _ = setup(tmp_path)
    b.ok("transport", {"action": "play"})
    assert b.err("freeze_start", {"guids": [gs[0]], "mode": "mono"})["message"] == "stop the transport first"
