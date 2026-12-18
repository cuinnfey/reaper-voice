"""The focus memory: "it", "them", "that track", "the same one", "louder", "a bit more", "undo that" with no LLM."""
import json

import pytest

from reaper_voice.hud import Hud
from reaper_voice.main import _focus_text, handle
from reaper_voice.router import fast_path

from test_real_session_matching import armed, by, rig, tr  # noqa: F401  (rig fixture)


def muted(m):
    return sorted(t["name"] for t in tr(m) if t["muted"])


def test_them_means_the_folder_children_just_armed(rig):
    m, box = rig
    handle("arm the kick", box)
    assert [t["name"] for t in box.focus.tracks] == ["Song1 20 kick in", "Song1 21 kick out"]
    handle("mute them", box)
    assert muted(m) == ["Song1 20 kick in", "Song1 21 kick out"]
    handle("unmute it", box)
    assert muted(m) == []


@pytest.mark.parametrize("word", ["it", "that track", "the same one", "those", "the same tracks"])
def test_pronouns_resolve_to_the_focus(rig, word):
    m, box = rig
    box.run("set_track_state", {"track": "sn top", "state": "arm"})
    r = box.run("set_track_state", {"track": word, "state": "mute"})
    assert r["ok"] and muted(m) == ["Song1 23 sn top"]


def test_it_with_no_focus_asks_for_a_name(rig):
    m, box = rig
    r = box.run("set_track_state", {"track": "it", "state": "mute"})
    assert not r["ok"] and r["needs"] == "retry" and muted(m) == []


def test_louder_a_bit_more_and_less_and_undo(rig):
    m, box = rig
    handle("arm the snare", box)
    handle("louder", box)
    assert by(m, "Song1 23 sn top")["vol_db"] == 1 and by(m, "Song1 24 sn bot")["vol_db"] == 1
    handle("a bit more", box)
    assert by(m, "Song1 23 sn top")["vol_db"] == 2
    handle("a bit less", box)                                                  # takes half of the last move back
    assert by(m, "Song1 23 sn top")["vol_db"] == 1.5
    handle("quieter", box)
    assert by(m, "Song1 24 sn bot")["vol_db"] == 0.5
    handle("undo that", box)
    assert by(m, "Song1 24 sn bot")["vol_db"] == 1.5


def test_more_with_nothing_before_it_does_not_guess(rig):
    m, box = rig
    reply, _ = handle("a bit more", box)
    assert "nothing to repeat" in reply and all(t["vol_db"] == 0 for t in tr(m))


def test_fast_path_phrases():
    assert fast_path.route("louder").tool == "adjust_volume_db" and fast_path.route("a lot quieter").args["delta_db"] == -3
    assert fast_path.route("make it a bit louder").args == {"targets": "it", "delta_db": 1.0}
    assert fast_path.route("a bit more").args == {"direction": "more"} and fast_path.route("less").args == {"direction": "less"}
    assert fast_path.route("undo that").args == {"action": "undo"}


def test_focus_forgets_after_five_commands(rig):
    m, box = rig
    handle("arm the juno", box)
    for _ in range(4):
        handle("what is the tempo", box)
    assert box.focus.active
    handle("what is the tempo", box)
    assert not box.focus.active
    r = box.run("set_track_state", {"track": "them", "state": "mute"})
    assert not r["ok"]


def test_focus_forgets_after_two_minutes(rig):
    m, box = rig
    handle("arm the juno", box)
    box.now[0] = 119
    assert box.focus.active
    box.now[0] = 121
    assert not box.focus.active and _focus_text(box) == ""


def test_a_new_target_replaces_the_focus_and_resets_the_clock(rig):
    m, box = rig
    handle("arm the juno", box)
    for _ in range(4):
        handle("what is the tempo", box)
    handle("mute the snare", box)
    for _ in range(4):
        handle("what is the tempo", box)
    assert box.focus.active and [t["name"] for t in box.focus.tracks] == ["Song1 23 sn top", "Song1 24 sn bot"]


def test_focus_shows_in_the_hud(rig, tmp_path):
    m, box = rig
    handle("arm the kick", box)
    assert _focus_text(box) == "kick in, kick out"
    hud = Hud(tmp_path)
    hud.focus = _focus_text(box)
    hud.write("ready", "ok")
    assert json.loads((tmp_path / "hud.json").read_text())["focus"] == "kick in, kick out"


def test_fx_focus_is_remembered(rig):
    m, box = rig
    box.run("add_fx", {"track": "sn top", "fx_name": "ReaEQ"})
    r = box.run("set_fx_param", {"track": "sn top", "fx": "ReaEQ", "param": "Gain-Band 1", "value": 1, "mode": "relative"})
    assert r["ok"] and box.focus.fx["fx"] == "ReaEQ" and "ReaEQ" in box.focus.describe()
    handle("a bit more", box)                                                  # repeats the plugin move, still on that track
    assert box.run("set_fx_param", {"track": None, "fx": None, "param": "Gain-Band 1", "value": 0, "mode": "relative"})["new"] == 2
