"""Track matching on the real names of demo-session (52 tracks, "Song1 <n> <name>", folders KICK, SNARE, JUNO...).
Mock REAPER only: nothing here touches a live session."""
import copy
import json
import tempfile
from datetime import date
from pathlib import Path

import pytest

from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings
from reaper_voice.main import handle
from reaper_voice.matching.tracks import Names, answer_choice, resolve, spoken_names
from reaper_voice.reaper_bridge.mock import MockReaperClient, _track

REAL = json.loads((Path(__file__).parent / "fixtures" / "real_session_tracks.json").read_text())


def project(flat=False):
    tracks = [_track(n, 0 if flat else d) for n, d in REAL if not (flat and d > 0)]      # flat: no folder tracks at all
    return {"project": {"guid": "{P-real}", "path": "/x/demo-session.RPP", "name": "demo-session"}, "tracks": tracks}


@pytest.fixture
def rig(tmp_path):
    t = [0.0]
    m = MockReaperClient(project())
    box = Toolbox(m, Settings(state_dir=str(tmp_path), gain_method="fader"), clock=lambda: t[0], today=lambda: date(2026, 12, 18))
    box.now = t
    return m, box


def by(m, name):
    return next(t for t in m.s["tracks"] if t["name"] == name)


def armed(m):
    return sorted(t["name"] for t in m.get_state()["tracks"] if t["armed"])


def tr(m):
    return m.get_state()["tracks"]


# ---------- (a) the shared prefix and track numbers ----------
def test_prefix_and_numbers_are_not_matched_or_spoken():
    ts = tr(MockReaperClient(project()))
    n = Names(ts)
    assert n.prefix == "song1" and n.numbered
    assert spoken_names([next(t for t in ts if t["name"] == "Song1 20 kick in")], ts) == ["kick in"]
    assert resolve("song1 kick in", ts).tracks[0]["name"] == "Song1 20 kick in"
    assert resolve("kick out", ts).tracks[0]["name"] == "Song1 21 kick out"
    assert resolve("sn bot", ts).tracks[0]["name"] == "Song1 24 sn bot"


def test_duplicate_spoken_names_keep_their_number():
    ts = tr(MockReaperClient(project()))
    v = [t for t in ts if t["name"].endswith("Verse 1")]
    assert spoken_names(v, ts) == ["68 Verse 1", "69 Verse 1"]
    assert sorted(spoken_names([t for t in ts if t["name"].endswith("piano L")], ts)) == ["55 piano L", "57 piano L", "59 piano L"]


# ---------- (b) folder awareness, (e) all of one folder: do all and say so ----------
@pytest.mark.parametrize("say,want", [
    ("arm the kick", ["Song1 20 kick in", "Song1 21 kick out"]),
    ("arm the snare", ["Song1 23 sn top", "Song1 24 sn bot"]),
    ("arm the juno", ["Song1 64-juno L", "Song1 65-juno R"]),
])
def test_arm_a_folder_arms_its_children_and_says_so(rig, say, want):
    m, box = rig
    reply, _ = handle(say, box)
    assert armed(m) == sorted(want)
    assert "folder" in reply and "Song1" not in reply


def test_kick_never_arms_the_drum_machine(rig):
    m, box = rig
    handle("arm the kick", box)
    assert "Song1 41-tr8s bd" not in armed(m)


def test_mute_and_volume_on_a_folder(rig):
    m, box = rig
    handle("mute the kick", box)
    assert by(m, "Song1 20 kick in")["muted"] and by(m, "Song1 21 kick out")["muted"] and not by(m, "Song1 41-tr8s bd")["muted"]
    r = box.run("adjust_volume_db", {"targets": "the snare", "delta_db": -2})
    assert r["ok"] and by(m, "Song1 23 sn top")["vol_db"] == -2 and by(m, "Song1 24 sn bot")["vol_db"] == -2


def test_destructive_op_on_a_folder_still_asks(rig):
    m, box = rig
    r = box.run("rename_track", {"track": "the kick", "new_name": "bd"})
    assert r["needs"] == "choose" and r["candidates"] == ["kick in", "kick out"]
    assert by(m, "Song1 20 kick in")["name"] == "Song1 20 kick in"


# ---------- (c) acoustic mics before drum machine ----------
def test_acoustic_beats_drum_machine_without_a_folder():
    ts = tr(MockReaperClient(project(flat=True)))
    r = resolve("kick", ts)
    assert r.status == "ambiguous" and sorted(t["name"] for t in r.candidates) == ["Song1 20 kick in", "Song1 21 kick out"]
    assert resolve("tr8s kick", ts).tracks[0]["name"] == "Song1 41-tr8s bd"
    assert resolve("the drum machine kick", ts).tracks[0]["name"] == "Song1 41-tr8s bd"


# ---------- (d) the follow-up to "which one" ----------
def ask_kick(box):
    r = box.run("rename_track", {"track": "kick", "new_name": "bd"})
    assert r["needs"] == "choose"
    return r


@pytest.mark.parametrize("answer,gone", [
    ("kick in", "Song1 21 kick out"), ("in", "Song1 21 kick out"), ("the in one", "Song1 21 kick out"),
    ("the out one", "Song1 20 kick in"), ("out", "Song1 20 kick in"), ("first", "Song1 21 kick out"), ("second", "Song1 20 kick in"),
    ("number 2", "Song1 20 kick in"), ("the last one", "Song1 20 kick in"), ("twenty", "Song1 21 kick out"),
    ("twenty one", "Song1 20 kick in"), ("number twenty", "Song1 21 kick out"),
])
def test_short_answers_pick_one(rig, answer, gone):
    """The answer renames one of the two kick mics to "bd"; `gone` is the one that must stay untouched."""
    m, box = rig
    ask_kick(box)
    reply, rec = handle(answer, box)
    assert rec["path"] == "choice", reply
    names = [t["name"] for t in tr(m)]
    assert "bd" in names and gone in names and names.count("bd") == 1


def test_both_and_all_run_on_every_candidate(rig):
    m, box = rig
    box.run("set_track_state", {"track": "piano L", "state": "arm"})          # three piano L tracks: asks
    assert box.has_choice()
    handle("all", box)
    assert armed(m) == ["Song1 55-piano L", "Song1 57 piano L", "Song1 59 piano L"]


def test_piano_answers_by_track_number_ordinal_or_negation(rig):
    m, box = rig
    for say, want in [("fifty seven", ["Song1 57 piano L"]), ("second", ["Song1 57 piano L"]), ("the last one", ["Song1 59 piano L"]),
                      ("not the fifty five", None)]:
        for t in m.s["tracks"]:
            t["armed"] = False
        box.run("set_track_state", {"track": "piano L", "state": "arm"})
        handle(say, box)
        if want:
            assert armed(m) == want
        else:                                                                 # two left: asks again with two
            assert box.has_choice() and len(box.choice["guids"]) == 2


def test_the_two_verse_one_tracks(rig):
    m, box = rig
    r = box.run("set_track_state", {"track": "verse one", "state": "mute"})
    assert r["candidates"] == ["68 Verse 1", "69 Verse 1"]
    handle("sixty nine", box)
    assert by(m, "Song1 69-Verse 1")["muted"] and not by(m, "Song1 68-Verse 1")["muted"]


def test_answer_choice_words_on_the_kick_and_drum_machine():
    ts = tr(MockReaperClient(project(flat=True)))
    c = [t for t in ts if t["name"] in ("Song1 20 kick in", "Song1 21 kick out", "Song1 41-tr8s bd")]
    pick = lambda s: sorted(t["name"] for t in (answer_choice(s, c, ts) or []))  # noqa: E731
    assert pick("not the tr8s") == ["Song1 20 kick in", "Song1 21 kick out"]
    assert pick("both") == sorted(t["name"] for t in c)
    assert pick("forty one") == ["Song1 41-tr8s bd"]
    assert pick("the tr8s one") == ["Song1 41-tr8s bd"]
    assert pick("mute the snare") == []                                       # not an answer: a new command


def test_a_new_command_is_not_taken_for_an_answer(rig):
    m, box = rig
    ask_kick(box)
    handle("mute the snare", box)
    assert by(m, "Song1 23 sn top")["muted"] and not box.has_choice()


def test_no_cancels_the_question(rig):
    m, box = rig
    ask_kick(box)
    reply, _ = handle("never mind", box)
    assert reply == "Cancelled." and not box.has_choice()


def test_question_times_out(rig):
    m, box = rig
    ask_kick(box)
    box.now[0] = 31
    assert not box.has_choice()


def test_pairs_by_side(rig):
    m, box = rig
    handle("mute the oh l", box)                                              # exact "oh l" (the 2nd pair is "oh l 2")
    assert [t["name"] for t in tr(m) if t["muted"]] == ["Song1 oh l"]


# ---------- the Whisper vocabulary ----------
def test_vocab_prompt_fits_the_real_session_and_is_short():
    from reaper_voice.stt.vocab import build_prompt, short_names
    st = MockReaperClient(project()).get_state()
    old = ", ".join(t["name"] for t in st["tracks"])
    assert len(old) > 600                                                      # the old prompt overflowed
    p = build_prompt(st)
    assert len(p) <= 600 and "Song1" not in p
    for want in ("KICK", "kick in", "kick out", "sn top", "juno L/R", "piano L/R", "oh L/R", "Verse"):
        assert want in p, (want, p)
    names = short_names(st["tracks"])
    assert len(names) == len({n.lower() for n in names})                       # no duplicates
    assert not any(w.isdigit() for n in names for w in n.split())               # no track numbers


def test_vocab_puts_the_most_used_tracks_first():
    from reaper_voice.stt.vocab import short_names
    st = MockReaperClient(project()).get_state()
    ts = st["tracks"]
    use = {next(t["guid"] for t in ts if t["name"].endswith("junk")): 5, next(t["guid"] for t in ts if t["name"].endswith("room")): 2}
    assert short_names(ts, use)[:2] == ["junk", "room"]
    assert short_names(ts)[0] == "MIX"                                         # no use: project order, folders first


def test_vocab_small_project_unchanged():
    from reaper_voice.stt.vocab import build_prompt
    p = build_prompt(MockReaperClient().get_state())
    assert "Snare Top" in p and "Kick In" in p


def test_vocab_usage_is_counted_by_the_toolbox(rig):
    m, box = rig
    handle("arm the kick", box)
    handle("mute the kick", box)
    assert box.usage[by(m, "Song1 20 kick in")["guid"]] == 2
