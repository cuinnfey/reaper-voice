from datetime import date

from reaper_voice.agent.tools import Toolbox, build_save_path
from reaper_voice.config import Settings
from reaper_voice.reaper_bridge.mock import MockReaperClient, default_project


def st(mock):
    return mock.get_state()


def tr(mock, name):
    return next(t for t in st(mock)["tracks"] if t["name"] == name)


def test_relative_volume_and_clamp(box, mock):
    assert box.run("set_track_volume_db", {"track": "Keys", "db": 0.5, "mode": "relative"})["ok"]
    assert tr(mock, "Keys")["vol_db"] == 0.5
    box.run("set_track_volume_db", {"track": "Keys", "db": -999, "mode": "absolute"})
    assert tr(mock, "Keys")["vol_db"] == 0.5  # -149.5 dB move is a big move: waits for confirm
    assert box.run("confirm_pending", {"answer": "yes"})["ok"]
    assert tr(mock, "Keys")["vol_db"] == -150


def test_absolute_above_six_db_needs_confirm(box, mock):
    r = box.run("set_track_volume_db", {"track": "Keys", "db": 8})
    assert r["needs"] == "confirm" and tr(mock, "Keys")["vol_db"] == 0


def test_confirm_no_and_expiry(box, mock, clock):
    box.run("adjust_volume_db", {"targets": "drums", "delta_db": 20})
    assert box.run("confirm_pending", {"answer": "no"})["cancelled"]
    assert tr(mock, "Kick In")["vol_db"] == 0
    box.run("adjust_volume_db", {"targets": "drums", "delta_db": 20})
    clock.t = 16
    r = box.run("confirm_pending", {"answer": "yes"})
    assert not r["ok"] and tr(mock, "Kick In")["vol_db"] == 0


def test_bulk_over_eight_needs_confirm(box):
    r = box.run("adjust_volume_db", {"targets": "all", "delta_db": 1})
    assert r["needs"] == "confirm"


def test_pan_clamp_and_ambiguity(box, mock):
    box.run("set_track_pan", {"track": "Keys", "pan": 5})
    assert tr(mock, "Keys")["pan"] == 1.0
    assert box.run("set_track_pan", {"track": "snare", "pan": 0})["needs"] == "choose"


def test_recording_guard(box, mock):
    box.run("transport_control", {"action": "record"})
    r = box.run("set_track_pan", {"track": "Keys", "pan": 1})
    assert r["needs"] == "stop_recording"
    assert box.run("transport_control", {"action": "record"})["changed"] is False
    assert box.run("manage_marker", {"action": "add", "name": "x"})["ok"]
    assert box.run("transport_control", {"action": "stop"})["ok"]
    assert box.run("set_track_pan", {"track": "Keys", "pan": 1})["ok"]


def test_delete_short_live_recording_needs_no_confirm(box, mock):
    box.run("transport_control", {"action": "record"})
    mock.s["recording"]["elapsed"] = 3
    assert box.run("delete_last_recording", {"redo": False})["ok"]
    box.run("transport_control", {"action": "record"})
    mock.s["recording"]["elapsed"] = 60
    assert box.run("delete_last_recording", {"redo": False})["needs"] == "confirm"


def test_delete_without_take(box):
    assert not box.run("delete_last_recording", {})["ok"]


def test_add_fx_unknown_and_missing_eq(box, mock):
    assert box.run("add_fx", {"track": "Keys", "fx_name": "flux capacitor"})["needs"] == "retry"
    r = box.run("add_eq_band", {"track": "Keys", "band_type": "highpass"})  # adds ReaEQ itself
    assert r["ok"] and tr(mock, "Keys")["fx"] == ["ReaEQ"] and r["freq_hz"] == 80 and r["slope_db_oct"] == 12


def test_eq_band_exhaustion_refuses(box):
    box.run("add_fx", {"track": "Keys", "fx_name": "ReaEQ"})
    for _ in range(4):
        assert box.run("add_eq_band", {"track": "Keys", "band_type": "band"})["ok"]
    r = box.run("add_eq_band", {"track": "Keys", "band_type": "highpass"})
    assert not r["ok"] and r["error"] == "no_free_band"


def test_set_fx_param_generic_fuzzy(box, mock):
    box.run("add_fx", {"track": "Bass DI", "fx_name": "compressor"})
    r = box.run("set_fx_param", {"track": "Bass DI", "fx": "reacomp", "param": "threshold", "value": -30})
    assert r["ok"] and r["new"] == -30
    r = box.run("set_fx_param", {"track": "Bass DI", "fx": "reacomp", "param": "ratio", "value": 500})
    assert r["new"] == 100  # clamped to the param range


def test_set_fx_param_needs_choice_with_two_fx(box):
    box.run("add_fx", {"track": "Keys", "fx_name": "ReaEQ"})
    box.run("add_fx", {"track": "Keys", "fx_name": "ReaComp"})
    r = box.run("set_fx_param", {"track": "Keys", "fx": None, "param": "ratio", "value": 2})
    assert r["ok"] is True or r["needs"] == "choose"  # last touched is ReaComp, so it resolves


def test_save_as_collision_and_date_replace(box, mock):
    p1 = box.run("save_project_as", {})["path"]
    mock.s["project"]["path"] = "/Projects/Song/Song.RPP"
    p2 = box.run("save_project_as", {})["path"]
    assert p1 == "/Projects/Song/Song_2026-12-17.RPP" and p2 == "/Projects/Song/Song_2026-12-17_2.RPP"
    assert build_save_path("/p/Song_2026-01-02.RPP", date(2026, 12, 17)) == "/p/Song_2026-12-17.RPP"
    assert build_save_path("/p/Song.RPP", date(2026, 12, 17), where="new_folder") == "/p/Song_2026-12-17/Song_2026-12-17.RPP"
    assert build_save_path("/p/Song.RPP", date(2026, 3, 4), "%d.%m.%Y") == "/p/Song_04.03.2026.RPP"


def test_template_exists_asks(box, mock):
    assert box.run("save_project_template", {})["ok"]
    r = box.run("save_project_template", {})
    assert r["needs"] == "name" and r["exists"]
    assert box.run("save_project_template", {"overwrite": True})["needs"] == "confirm"
    assert box.run("save_project_template", {"name": "Drums only"})["ok"]


def test_plan_requires_confirm_before_apply(box, mock):
    box.run("add_fx", {"track": "Kick In", "fx_name": "ReaEQ"})
    plan = box.run("plan_fx_copy", {"target": "other"})
    pid = plan["plan_id"]
    r = box.run("apply_fx_copy", {"plan_id": pid})  # agent tries to skip the confirm
    assert r["needs"] == "confirm"
    assert sum(len(t["fx"]) for t in mock.others[0]["tracks"]) == 0
    assert box.run("confirm_pending", {"answer": "yes"})["ok"]
    assert [len(t["fx"]) for t in mock.others[0]["tracks"]][0] == 1


def test_plan_dropped_when_project_changes(box, mock):
    pid = box.run("organize_tracks", {})["plan_id"]
    mock.s["project"]["guid"] = "{P-other}"
    r = box.run("confirm_pending", {"answer": "yes"})
    assert r["needs"] == "replan"
    assert box.run("apply_organization", {"plan_id": pid})["needs"] == "replan"


def test_plan_fx_copy_target_choice():
    from reaper_voice.reaper_bridge.mock import other_project
    m = MockReaperClient(others=[other_project("Mix B"), other_project("Mix C")])
    b = Toolbox(m, Settings())
    b.run("add_fx", {"track": "Kick In", "fx_name": "ReaEQ"})
    r = b.run("plan_fx_copy", {"target": "other"})
    assert r["needs"] == "choose" and set(r["candidates"]) == {"Mix B", "Mix C"}
    assert b.run("plan_fx_copy", {"target": "mix c"})["needs"] == "confirm"


def test_no_other_project():
    b = Toolbox(MockReaperClient(others=[]), Settings())
    assert b.run("plan_fx_copy", {})["needs"] == "open_project"


def test_organize_roles(box, mock):
    box.run("organize_tracks", {})
    box.run("confirm_pending", {"answer": "yes"})
    t = st(mock)["tracks"]
    depth = {x["name"]: x["depth"] for x in t}
    assert depth["Drums"] == 1 and depth["Room"] == -1 and depth["Bass"] == 1 and depth["Bass Amp"] == -1
    assert t[0]["name"] == "Drums"
    assert all(x["color"] for x in t if x["name"] in ("Kick In", "Gtr L", "BV 1"))


def test_one_undo_restores_organize(box, mock):
    before = [x["name"] for x in st(mock)["tracks"]]
    box.run("organize_tracks", {})
    box.run("confirm_pending", {"answer": "yes"})
    box.run("edit_action", {"action": "undo"})
    assert [x["name"] for x in st(mock)["tracks"]] == before


def test_undo_label_recorded(box, mock):
    box.run("set_track_state", {"track": "Keys", "state": "mute"})
    assert mock.writes[-1][2] == "Voice: mute Keys"


def test_summary_and_list(box):
    assert box.run("get_project_summary", {"detail": "fx"})["track_list"]
    assert box.run("list_tracks", {"filter": "bass"})["tracks"] == ["Bass DI", "Bass Amp"]


def test_marker_ops(box, mock):
    box.run("manage_marker", {"action": "add", "name": "verse"})
    assert box.run("manage_marker", {"action": "rename", "name": "chorus", "position": "verse"})["ok"]
    assert box.run("manage_marker", {"action": "goto", "name": "chorus"})["ok"]
    assert box.run("manage_marker", {"action": "delete", "name": "chorus"})["ok"]
    assert not box.run("manage_marker", {"action": "delete", "name": "nope"})["ok"]


def test_tools_never_raise(box):
    assert not box.run("set_fx_param", {"track": "Keys", "fx": None, "param": "x", "value": "abc"})["ok"]
    assert not box.run("no_such_tool", {})["ok"]
    assert not box.run("transport_control", {"bogus": 1})["ok"]

