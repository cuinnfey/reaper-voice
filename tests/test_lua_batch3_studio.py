"""Batch 3 part B in the bridge: remove plugin, delete tracks, inputs, record modes, takes, regions, tempo, automation (fake REAPER)."""
import pytest

from lua_harness import LuaBridge

pytest.importorskip("lupa")


def setup(tmp_path, *specs):
    b = LuaBridge(tmp_path)
    b.tracks(*(specs or ("Kick", "Snare", "Bass")))
    return b, [t["guid"] for t in b.state()["tracks"]]


def names(b):
    return [t["name"] for t in b.state()["tracks"]]


def test_remove_fx_highest_index_first_and_validates_before_deleting(tmp_path):
    b, gs = setup(tmp_path)
    for fx in ("ReaEQ", "ReaComp"):
        b.ok("add_fx", {"guid": gs[0], "fx": fx, "fx_window": "never"})
    assert b.err("remove_fx", {"items": [{"guid": gs[0], "fx_index": 0}, {"guid": gs[0], "fx_index": 9}]})["code"] == "not_found"
    assert len(b.state()["tracks"][0]["fx"]) == 2                              # nothing was deleted
    assert b.ok("remove_fx", {"items": [{"guid": gs[0], "fx_index": 0}, {"guid": gs[0], "fx_index": 1}]})["removed"] == 2
    assert b.state()["tracks"][0]["fx"] == []


def test_delete_tracks_moves_the_folder_close_up(tmp_path):
    b, gs = setup(tmp_path, ("Drums", 1), "Kick", ("Snare", -1), "Bass")
    b.ok("delete_tracks", {"guids": [gs[2]]})                                  # the track that closes the folder
    st = b.state()["tracks"]
    assert [t["name"] for t in st] == ["Drums", "Kick", "Bass"] and [t["depth"] for t in st] == [1, -1, 0]
    b.ok("delete_tracks", {"guids": [gs[0], gs[1]]})
    assert names(b) == ["Bass"]
    assert b.err("delete_tracks", {"guids": ["nope"]})["code"] == "not_found"


def test_set_input_reads_back_the_name_and_checks_the_device(tmp_path):
    b, gs = setup(tmp_path)
    r = b.ok("set_input", {"guids": [gs[0]], "kind": "mono", "channel": 3})
    assert r["tracks"][0]["channel"] == 3 and r["tracks"][0]["names"] == ["Input 3"]
    r = b.ok("set_input", {"guids": [gs[1]], "kind": "stereo", "channel": 5, "monitor": 1})
    assert r["tracks"][0]["kind"] == "stereo" and r["tracks"][0]["monitor"] == 1
    assert b.err("set_input", {"guids": [gs[0]], "kind": "mono", "channel": 99})["message"] == "The device has 8 inputs"
    assert b.ok("set_input", {"guids": [gs[0]], "monitor": 2})["tracks"][0]["monitor"] == 2


def test_record_modes_read_the_toggles_and_refuse_while_recording(tmp_path):
    b, gs = setup(tmp_path)
    assert b.ok("record_mode", {})["mode"] == "normal"
    assert b.err("record_mode", {"mode": "punch_time"})["message"] == "no time selection to punch in"
    b.ok("set_loop", {"start": {"bar": 2}, "end": {"bar": 4}, "enable": False})
    assert b.ok("record_mode", {"mode": "punch_time"})["mode"] == "punch_time"
    assert b.ok("record_mode", {"mode": "punch_items"})["mode"] == "punch_items"
    assert b.ok("record_mode", {"mode": "loop"})["loop"] is True
    r = b.ok("record_mode", {"pre_roll": True})
    assert r["pre_roll"] is True
    assert b.ok("record_mode", {"pre_roll": True})["pre_roll"] is True        # already on: not toggled back
    assert b.ok("record_mode", {"count_in": True})["count_in"] is True
    assert b.err("record_mode", {"mode": "sideways"})["code"] == "bad_args"


def test_take_actions_select_the_named_tracks_items_only(tmp_path):
    b, gs = setup(tmp_path)
    b.R.add_item(b.R.projects[1].tracks[1])
    b.R.add_item(b.R.projects[1].tracks[2])
    assert b.err("take_action", {"action": "next", "guids": [gs[2]]})["message"] == "no items selected"
    assert b.ok("take_info", {"guids": [gs[0]]})["items"] == 1
    assert b.ok("take_action", {"action": "next", "guids": [gs[0]]})["items"] == 1
    assert b.R.take_calls == 1
    assert b.err("take_action", {"action": "explode"})["code"] == "bad_args"


def test_regions_add_rename_goto_delete(tmp_path):
    b, _ = setup(tmp_path)
    r = b.ok("region", {"action": "add", "name": "verse", "start": {"seconds": 2}, "end": {"seconds": 10}})
    assert r["regions"] == 1 and r["end"] == 10
    assert b.err("region", {"action": "add", "name": "x", "start": {"seconds": 5}, "end": {"seconds": 5}})["code"] == "bad_args"
    assert b.ok("region", {"action": "rename", "old_name": "verse", "name": "chorus"})["name"] == "chorus"
    assert b.ok("region", {"action": "goto", "name": "chor"})["time"] == 2
    b.ok("set_loop", {"start": {"seconds": 1}, "end": {"seconds": 3}, "enable": False})
    assert b.ok("region", {"action": "from_time_selection", "name": "intro"})["regions"] == 2
    b.ok("marker", {"action": "add", "name": "m1", "position": "4"})
    b.ok("marker", {"action": "add", "name": "m2", "position": "8"})
    assert b.ok("region", {"action": "from_markers", "name": "mid", "start": {"marker": "m1"}, "end": {"marker": "m2"}})["end"] == 8
    assert b.ok("region", {"action": "delete", "name": "intro"})["regions"] == 2
    assert b.err("region", {"action": "delete", "name": "zzz"})["code"] == "not_found"
    assert b.err("region", {"action": "from_items"})["message"] == "no items selected"


def test_tempo_and_time_signature(tmp_path):
    b, _ = setup(tmp_path)
    assert b.ok("set_tempo", {"bpm": 92}) == {"bpm": 92, "num": 4, "den": 4, "at": 0}
    r = b.ok("set_tempo", {"num": 6, "den": 8, "at": {"seconds": 10}})
    assert (r["num"], r["den"], r["bpm"], r["at"]) == (6, 8, 92, 10)
    assert b.err("set_tempo", {"bpm": 900})["code"] == "bad_args"
    assert b.err("set_tempo", {})["code"] == "bad_args"


def test_automation_modes_per_track_and_global(tmp_path):
    b, gs = setup(tmp_path)
    assert b.ok("set_automation_mode", {"guids": [gs[0], gs[1]], "mode": 1})["changed"] == 2
    assert b.ok("describe_track", {"guid": gs[1]})["automation"] == 1
    assert b.ok("set_automation_mode", {"global": 6})["global"] == 6 and b.R.global_auto == 6
    assert b.err("set_automation_mode", {"guids": gs, "mode": 9})["code"] == "bad_args"
