"""Batch 3 part A in the bridge: plugin windows, the mixer toggle, a list setting set by its shown word (fake REAPER)."""
import pytest

from lua_harness import LuaBridge

pytest.importorskip("lupa")


def setup(tmp_path):
    b = LuaBridge(tmp_path)
    b.tracks("Kick", "Snare")
    return b, [t["guid"] for t in b.state()["tracks"]]


def floating(b):
    return [(t.props.P_NAME, i) for t in b.R.projects[1].tracks.values() for i, f in enumerate(t.fx.values()) if f.float]


def test_fx_show_opens_and_closes_one_window_and_is_idempotent(tmp_path):
    b, gs = setup(tmp_path)
    b.ok("add_fx", {"guid": gs[0], "fx": "ReaEQ", "fx_window": "never"})
    assert floating(b) == []
    r = b.ok("fx_show", {"guid": gs[0], "fx_index": 0, "state": "show"})
    assert r["open"] is True and r["changed"] is True and floating(b) == [("Kick", 0)]
    assert b.ok("fx_show", {"guid": gs[0], "fx_index": 0, "state": "show"})["changed"] is False       # already open: no second call
    r = b.ok("fx_show", {"guid": gs[0], "fx_index": 0, "state": "hide"})
    assert r["open"] is False and floating(b) == []
    assert b.err("fx_show", {"guid": gs[0], "fx_index": 5, "state": "show"})["code"] == "not_found"


def test_close_all_fx_windows_only_touches_named_tracks(tmp_path):
    b, gs = setup(tmp_path)
    for g in gs:
        b.ok("add_fx", {"guid": g, "fx": "ReaEQ", "fx_window": "always"})
    assert len(floating(b)) == 2
    assert b.ok("ui_view", {"what": "fx_windows", "guids": [gs[0]]})["closed"] == 1
    assert floating(b) == [("Snare", 0)]
    assert b.ok("ui_view", {"what": "fx_windows"})["closed"] == 1 and floating(b) == []
    assert b.ok("ui_view", {"what": "fx_windows"})["closed"] == 0


def test_mixer_reads_the_toggle_first(tmp_path):
    b, _ = setup(tmp_path)
    assert b.ok("ui_view", {"what": "mixer", "state": "show"}) == {"visible": True, "was": False, "changed": True}
    assert b.ok("ui_view", {"what": "mixer", "state": "show"})["changed"] is False                    # not toggled back
    assert b.ok("ui_view", {"what": "mixer", "state": "toggle"})["visible"] is False
    assert b.ok("ui_view", {"what": "mixer", "state": "hide"})["changed"] is False
    assert b.err("ui_view", {"what": "nope"})["code"] == "bad_args"


def test_list_setting_by_its_shown_word(tmp_path):
    b, gs = setup(tmp_path)
    b.ok("add_fx", {"guid": gs[1], "fx": "ReaComp", "fx_window": "never"})
    r = b.ok("set_fx_param", {"guid": gs[1], "fx_index": 0, "param": "Detector input", "value": 0, "display": "aux"})
    assert r["display"] == "Auxiliary Input L+R"
    assert b.err("set_fx_param", {"guid": gs[1], "fx_index": 0, "param": "Detector input", "value": 0, "display": "zzz"})["code"] == "not_found"
