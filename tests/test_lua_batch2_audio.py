"""Batch 2 part 2 bridge ops under lupa: list_items, apply_edits, review_markers, add_eq_bands, mic baseline, undo_info."""
import pytest

from lua_harness import LuaBridge

pytest.importorskip("lupa")


@pytest.fixture
def b(tmp_path):
    return LuaBridge(tmp_path)


def item(b, tr, pos=0.0, length=4.0, file="/a.wav", **take):
    it = b.R.add_item(tr, 1)
    it.pos, it.len = pos, length
    it.take.src.file = file
    for k, v in take.items():
        setattr(it.take, k, v)
    return it


def test_list_items_reports_what_python_needs(b):
    v, k = b.tracks("Vox", "Kick")
    i1 = item(b, v, 1.0, 3.0, "/v.wav")
    item(b, v, 5.0, 2.0, "/v2.wav", stretch=2, fx=1)
    r = b.ok("list_items", {"guids": [v.guid]})
    a, c = r["items"]
    assert a["guid"] == i1.guid and a["pos"] == 1.0 and a["len"] == 3.0 and a["file"] == "/v.wav" and a["vol"] == 1.0
    assert a["take_vol"] == 1.0 and a["playrate"] == 1.0 and a["startoffs"] == 0 and a["samplerate"] == 48000 and a["channels"] == 1
    assert a["section"] is False and a["reversed"] is False and c["stretch_markers"] == 2 and c["take_fx"] == 1
    assert r["tracks"][0]["name"] == "Vox" and r["tracks"][0]["phase"] is False
    assert b.err("list_items", {"guids": ["{nope}"]})["code"] == "not_found"


def test_apply_edits_split_set_move_trim_delete_in_one_block(b):
    (v,) = b.tracks("Vox")
    it = item(b, v, 0.0, 6.0)
    n = len(b.undo())
    r = b.ok("apply_edits", {"edits": [
        {"kind": "item_split", "id": "s", "item": it.guid, "at": [2.0, 4.0]},
        {"kind": "item_set", "item": {"ref": "s", "piece": 2}, "vol_mul": 0.5, "fade_in": 0.01, "fade_out": 0.02},
        {"kind": "item_move", "item": {"ref": "s", "piece": 3}, "delta_s": 0.1},
        {"kind": "item_trim", "item": {"ref": "s", "piece": 3}, "left_s": 0.05},
        {"kind": "item_delete", "item": {"ref": "s", "piece": 1}},
    ]})
    assert (r["split"], r["set"], r["moved"], r["trimmed"], r["deleted"]) == (2, 1, 1, 1, 1)
    items = sorted(v["items"].values(), key=lambda x: x.pos)
    assert len(items) == 2
    mid, last = items
    assert (mid.pos, mid.len, mid.props.D_VOL, mid.props.D_FADEINLEN) == (2.0, 2.0, 0.5, 0.01)
    assert last.pos == pytest.approx(4.15) and last.len == pytest.approx(1.95) and last.take.props.D_STARTOFFS == pytest.approx(4.05)
    assert [x[0] for x in b.undo()[n:]] == ["begin", "end"]


def test_apply_edits_validates_everything_before_writing(b):
    (v,) = b.tracks("Vox")
    it = item(b, v, 0.0, 6.0)
    for edits, why in [
        ([{"kind": "item_split", "id": "s", "item": it.guid, "at": [7.0]}], "inside the item"),
        ([{"kind": "item_split", "id": "s", "item": it.guid, "at": [3.0, 2.0]}], "rise"),
        ([{"kind": "item_set", "item": {"ref": "x", "piece": 1}}], "unknown split"),
        ([{"kind": "item_split", "id": "s", "item": it.guid, "at": [2.0]}, {"kind": "item_set", "item": {"ref": "s", "piece": 3}}], "has 2 pieces"),
        ([{"kind": "item_set", "item": "{gone}"}], "item not found"),
        ([{"kind": "track_set", "guid": v.guid, "set": {"D_VOL": 1}}], "cannot set"),
        ([{"kind": "wobble"}], "unknown kind"),
    ]:
        e = b.err("apply_edits", {"edits": edits})
        assert e["code"] == "bad_args" and why in e["message"], (why, e)
    assert len(v["items"]) == 1 and v["items"][1].len == 6.0 and not b.R.splits


def test_track_set_and_region_delete(b):
    (m,) = b.tracks("Snare Bottom")
    b.ok("review_markers", {"regions": [{"start": 1.0, "end": 1.3, "name": "vb:breath 1 (0.8)"}, {"start": 2.0, "end": 2.4, "name": "vb:breath 2"}]})
    b.R.AddProjectMarker2(0, True, 5.0, 6.0, "Chorus", -1, 0)
    r = b.ok("apply_edits", {"edits": [{"kind": "track_set", "guid": m.guid, "set": {"D_PLAY_OFFSET": -19, "I_PLAY_OFFSET_FLAG": 2, "B_PHASE": 1}},
                                        {"kind": "region_delete", "prefix": "vb:breath"}]})
    assert r["tracks"] == 1 and r["regions"] == 2
    assert (m.props.D_PLAY_OFFSET, m.props.I_PLAY_OFFSET_FLAG, m.props.B_PHASE) == (-19, 2, 1)
    names = [x["name"] for x in b.ok("list_markers")["markers"]]
    assert names == ["Chorus"]                                                   # the user's own region stays


def test_review_markers_replace_and_validate(b):
    b.tracks("Vox")
    b.ok("review_markers", {"regions": [{"start": 1.0, "end": 1.3, "name": "vb:breath 1"}]})
    r = b.ok("review_markers", {"clear_prefix": "vb:breath", "regions": [{"start": 3.0, "end": 3.2, "name": "vb:breath 1"},
                                                                         {"start": 4.0, "end": 4.2, "name": "vb:breath 2"}]})
    assert (r["cleared"], r["added"]) == (1, 2)
    assert [x["pos"] for x in b.ok("list_markers")["markers"] if x["region"]] == [3.0, 4.0]
    assert b.err("review_markers", {"regions": [{"start": 3.0, "end": 2.0, "name": "x"}]})["code"] == "bad_args"


def test_add_eq_bands_on_several_tracks_adds_reaeq(tmp_path):
    b = LuaBridge(tmp_path, reaeq_free_bands=4)
    s, k = b.tracks("Snare", "Kick")
    r = b.ok("add_eq_bands", {"ensure_fx": True, "tracks": [
        {"guid": s.guid, "bands": [{"band_type": "band", "freq_hz": 410, "gain_db": -3.8, "q": 6.9},
                                   {"band_type": "notch", "freq_hz": 3200, "gain_db": -6, "q": 16}]},
        {"guid": k.guid, "bands": [{"band_type": "band", "freq_hz": 90, "gain_db": -2, "q": 8}]}]})
    assert [len(t["bands"]) for t in r["tracks"]] == [2, 1] and len(s.fx) == 1 and len(k.fx) == 1
    assert b.err("add_eq_bands", {"tracks": [{"guid": s.guid, "bands": []}]})["code"] == "bad_args"
    (t3,) = b.tracks("Tom")
    assert b.err("add_eq_bands", {"tracks": [{"guid": t3.guid, "bands": [{"band_type": "band"}]}]})["code"] == "not_found"
    assert len(t3.fx) == 0


def test_mic_baseline_and_undo_info(b):
    b.tracks("Kick")
    assert b.ok("mic_baseline_get") == {"found": False, "data": ""}
    b.ok("mic_baseline_set", {"data": '{"Snare Top": {}}'}, label="Voice: save mic baseline")
    assert b.ok("mic_baseline_get") == {"found": True, "data": '{"Snare Top": {}}'}
    assert b.ok("undo_info")["top"] == "Voice: save mic baseline"
