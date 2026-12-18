"""Batch 2 part 3 bridge ops under lupa: read_notes, write_notes, stretch markers, plain review markers."""
import pytest

from lua_harness import LuaBridge

pytest.importorskip("lupa")


@pytest.fixture
def b(tmp_path):
    return LuaBridge(tmp_path)


def midi(b, tr, notes, pos=2.0):
    t = b.lua.table_from([b.lua.table_from({"s": s, "e": e, "p": p, "v": v}) for s, e, p, v in notes])
    return b.R.add_midi_item(tr, pos, 8.0, t, 960)


def test_read_notes(b):
    (d,) = b.tracks("Drums")
    it = midi(b, d, [(0, 100, 36, 100), (480, 580, 42, 70)])
    r = b.ok("read_notes", {"items": [it.guid]})["takes"][0]
    assert r["ppq_per_qn"] == 960 and r["pos"] == 2.0 and r["hash"].startswith("2:")
    n = r["notes"][1]
    assert n[:6] == [1, 480, 580, 0, 42, 70] and n[6] is False
    assert n[8] == pytest.approx(4.5) and n[9] == pytest.approx(2.25) and n[10] == pytest.approx(0.5)     # QN, time, s per QN
    assert n[11] == pytest.approx(4.0)                                                                # bar start QN
    (a,) = b.tracks("Audio")
    au = b.R.add_item(a, 2)
    assert b.err("read_notes", {"items": [au.guid]})["code"] == "refused"
    assert b.err("read_notes", {"items": ["{none}"]})["code"] == "not_found"


def test_write_notes_set_delete_sort_and_hash(b):
    (d,) = b.tracks("Drums")
    it = midi(b, d, [(0, 100, 36, 100), (480, 580, 42, 70), (960, 1060, 38, 12)])
    h = b.ok("read_notes", {"items": [it.guid]})["takes"][0]["hash"]
    n_undo = len(b.undo())
    r = b.ok("write_notes", {"edits": [{"item": it.guid, "hash": h, "set": [[0, 500, 600, None, None], [1, None, None, 300, True]],
                                         "delete": [2]}]})
    assert (r["set"], r["deleted"]) == (2, 1)
    ns = [(n.s, n.e, n.p, n.v, bool(n.mu)) for n in it.take.notes.values()]
    assert ns == [(480, 580, 42, 127, True), (500, 600, 36, 100, False)]                              # sorted, vel clamped
    assert it.take.sort_off and it.take.sorted == 1 and [x[0] for x in b.undo()[n_undo:]] == ["begin", "end"]
    e = b.err("write_notes", {"edits": [{"item": it.guid, "hash": h, "set": [[0, 1, 2, None, None]]}]})
    assert e["code"] == "refused" and "changed" in e["message"]                                       # old hash
    h2 = b.ok("read_notes", {"items": [it.guid]})["takes"][0]["hash"]
    assert b.err("write_notes", {"edits": [{"item": it.guid, "hash": h2, "set": [[9, 1, 2, None, None]]}]})["code"] == "bad_args"
    assert b.err("write_notes", {"edits": [{"item": it.guid, "hash": h2, "delete": [5]}]})["code"] == "bad_args"
    assert len(it.take.notes) == 2                                                                    # nothing written on refusal


def test_stretch_markers_and_plain_markers(b):
    (a,) = b.tracks("Snare")
    it = b.R.add_item(a, 1)
    it.pos, it.len = 0.0, 4.0
    r = b.ok("apply_edits", {"edits": [{"kind": "stretch_markers", "item": it.guid, "markers": [[0.5, 0.49], [1.0, 1.0]]}]})
    assert r["stretch"] == 2 and it.take.stretch == 2
    assert b.err("apply_edits", {"edits": [{"kind": "stretch_markers", "item": it.guid, "markers": []}]})["code"] == "bad_args"
    b.ok("review_markers", {"regions": [{"start": 1.0, "marker": True, "name": "vb:hit +4"}, {"start": 2.0, "marker": True, "name": "vb:hit -3"}]})
    ms = b.ok("list_markers")["markers"]
    assert [(m["name"], m["region"]) for m in ms] == [("vb:hit +4", False), ("vb:hit -3", False)]
    assert b.ok("review_markers", {"clear_prefix": "vb:hit"})["cleared"] == 2
    b.ok("review_markers", {"regions": [{"start": 1.0, "marker": True, "name": "vb:hit +4"}]})
    assert b.ok("apply_edits", {"edits": [{"kind": "region_delete", "prefix": "vb:hit"}]})["regions"] == 1
    assert b.ok("list_markers")["markers"] == []


def test_list_items_flags_midi_and_selection(b):
    (d,) = b.tracks("Drums")
    it = midi(b, d, [(0, 100, 36, 100)])
    it.selected = True
    r = b.ok("list_items", {"guids": [d.guid]})["items"][0]
    assert r["midi"] is True and r["selected"] is True


def test_create_midi_item(b):
    (d,) = b.tracks("Drums")
    r = b.ok("create_midi_item", {"guid": d.guid, "pos": 1.0, "len": 4.0, "notes": [[0.5, 0.25, 36, 100], [0, 0.1, 42, 60]]})
    it = d["items"][1]
    assert r["notes"] == 2 and it.take.midi and [(n.s, n.p) for n in it.take.notes.values()] == [(0, 42), (480, 36)]
    assert b.err("create_midi_item", {"guid": d.guid, "pos": 0, "len": 0})["code"] == "bad_args"
