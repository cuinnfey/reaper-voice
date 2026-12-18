"""Plugin names said by voice (what Whisper really writes) and group words ("the drum tracks"). Mock REAPER only."""
import json
from datetime import date
from pathlib import Path

import pytest

from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings
from reaper_voice.matching.fx import Catalog, normalize_spoken_fx, resolve_fx_entry
from reaper_voice.matching.tracks import resolve, spoken_names
from reaper_voice.reaper_bridge.mock import MockReaperClient
from test_real_session_matching import project

FX = Catalog.from_reply({"entries": json.loads((Path(__file__).parent / "fixtures" / "fx_list.json").read_text())})

# (what Whisper wrote, the plugin it must resolve to). Realistic: letters spelled, split, homophones, number words, vendor prefix.
SAID = [
    ("h e q", "H-EQ"), ("heq", "H-EQ"), ("H-EQ", "H-EQ"), ("aitch e q", "H-EQ"), ("age eq", "H-EQ"), ("H. E. Q.", "H-EQ"),
    ("h dash e q", "H-EQ"), ("pro q three", "Pro-Q 3"), ("pro q 3", "Pro-Q 3"), ("pro queue 3", "Pro-Q 3"), ("fabfilter pro q three", "Pro-Q 3"),
    ("c 6", "C6"), ("c six", "C6"), ("see six", "C6"), ("la two a", "LA-2A"), ("L A 2 A", "LA-2A"), ("la 2a", "LA-2A"),
    ("eleven seventy six", "1176"), ("11 76", "1176"), ("the 1176", "1176"),
]


@pytest.mark.parametrize("said,want", SAID)
def test_whisper_plugin_names(said, want):
    r = resolve_fx_entry(said, FX)
    assert r.entry and want.lower() in r.entry.name.lower(), (said, r)


def test_stereo_word_is_kept_with_a_spelled_name():
    assert resolve_fx_entry("h e q stereo", FX).entry.variant == "stereo"


@pytest.mark.parametrize("said,want", [
    ("h e q", "heq"), ("h q", "hq"), ("aitch eq", "h eq"), ("pro q three", "pro q 3"), ("c 6", "c6"), ("c six", "c6"),
    ("la two a", "la 2a"), ("eleven seventy six", "1176"), ("H-E-Q", "heq"), ("pro queue 3", "pro q 3")])
def test_normalizer(said, want):
    assert normalize_spoken_fx(said) == want


def test_squashed_compare_ignores_spaces_dashes_dots():
    for q in ("h-e-q", "h.e.q", "H EQ", "heq"):
        assert resolve_fx_entry(q, FX).entry.base == "H-EQ"


def test_vocab_prompt_names_the_go_to_plugins():
    from reaper_voice.stt.vocab import build_prompt, plugin_terms
    t = plugin_terms([])
    assert "H-EQ" in t and "Pro-Q 3" in t and "1176" in t
    p = build_prompt(MockReaperClient(project()).get_state())
    assert len(p) <= 600 and "H-EQ" in p and "kick in" in p


# ---------- groups ----------
@pytest.fixture
def rig(tmp_path):
    m = MockReaperClient(project())
    return m, Toolbox(m, Settings(state_dir=str(tmp_path), gain_method="fader"), today=lambda: date(2026, 12, 18))


@pytest.mark.parametrize("said", ["the drum tracks", "drum tracks", "all the drums", "the drums", "every drum", "all of the drums"])
def test_group_phrases_mean_all_of_them_and_leave_out_junk(said):
    ts = project()["tracks"]
    r = resolve(said, ts)
    names = spoken_names(r.tracks, ts)
    assert r.ok and r.group and "room" in names and "kick in" in names and "oh r" in names
    assert "junk" not in names and not any("tr8s" in n for n in names)


def test_every_vocal_is_a_group_and_singular_kick_still_asks():
    ts = project()["tracks"]
    assert resolve("every vocal", ts).group
    k = resolve("the kick", ts)
    assert k.status == "ambiguous"


def test_a_group_keeps_junk_when_it_is_named():
    ts = project()["tracks"]
    assert resolve("junk", ts).tracks[0]["name"].endswith("junk")


def test_add_fx_to_the_drum_tracks_shows_one_plan_and_one_yes(rig):
    m, box = rig
    r = box.run("add_fx", {"track": "the drum tracks", "fx_name": "h e q"})
    assert r["needs"] == "confirm" and "9 tracks" in r["summary"] and "kick in" in r["summary"] and "junk" not in r["summary"]
    assert not any(t["fx"] for t in m.get_state()["tracks"])                 # nothing yet
    r = box.run("confirm_pending", {"answer": "yes"})
    assert r["ok"], r
    drums = [t for t in m.get_state()["tracks"] if t["fx"]]
    assert len(drums) == 9 and all("EQ" in t["fx"][0] for t in drums)


def test_add_fx_to_a_short_group_runs_at_once(rig):
    m, box = rig
    r = box.run("add_fx", {"track": "the piano tracks", "fx_name": "reaeq"})
    assert r["ok"] and "tracks" in r["summary"]
    assert len([t for t in m.get_state()["tracks"] if t["fx"]]) >= 2


def test_add_fx_folder_name_means_its_children(rig):
    m, box = rig
    r = box.run("add_fx", {"track": "the kick", "fx_name": "reaeq"})
    assert r["ok"] and sorted(r["tracks"]) == ["Song1 20 kick in", "Song1 21 kick out"]


def test_add_fx_real_tie_asks_and_lists_only_the_tied(tmp_path):
    from reaper_voice.reaper_bridge.mock import _track
    m = MockReaperClient({"project": {"guid": "{P}", "path": "/x/a.RPP", "name": "a"},
                          "tracks": [_track("Lead Vox", 0), _track("Double Vox", 0), _track("Bass", 0), _track("Drums", 0)]})
    box = Toolbox(m, Settings(state_dir=str(tmp_path)))
    r = box.run("add_fx", {"track": "the vox", "fx_name": "reaeq"})
    assert r["needs"] == "choose" and sorted(r["candidates"]) == ["Double Vox", "Lead Vox"]


def test_bypass_and_param_on_a_group(rig):
    m, box = rig
    for n in ("piano L", "piano R"):
        pass
    box.run("add_fx", {"track": "the piano tracks", "fx_name": "reaeq"})
    r = box.run("fx_enable", {"track": "the piano tracks", "fx": "reaeq", "enabled": False})
    assert r["ok"] and "Done on" in r["summary"]
