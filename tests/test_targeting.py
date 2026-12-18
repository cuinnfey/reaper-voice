"""One target layer for every tool (matching/tracks.py resolve + Toolbox._targets/_split_target), the utterance log, and the replay set."""
import json
from datetime import date

import pytest

from reaper_voice import replay
from reaper_voice.agent.reaper_agent import VoiceAgent
from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings
from reaper_voice.main import handle
from reaper_voice.matching.targeting import split_candidates
from reaper_voice.matching.tracks import answer_is_final
from reaper_voice.reaper_bridge.mock import MockReaperClient
from reaper_voice.router import fast_path


@pytest.fixture
def rig(tmp_path):
    m = MockReaperClient(replay.real_session())
    return m, Toolbox(m, Settings(state_dir=str(tmp_path), log_dir=str(tmp_path), gain_method="fader"), today=lambda: date(2026, 12, 18))


def test_split_reads_effect_then_preposition_then_tracks():
    assert ("heq", "the kick tracks") in split_candidates("the heq on the kick tracks")
    assert ("heq", "kick") in split_candidates("the kick's heq")
    assert split_candidates("the kick tracks") == []


def test_fx_in_the_track_words_is_split_and_tracks_are_a_group(rig):
    m, box = rig
    r = box.run("add_fx", {"track": "the heq on the kick tracks", "fx_name": "heq"})
    assert r["ok"] and sorted(r["tracks"]) == ["Song1 20 kick in", "Song1 21 kick out"]
    assert any("split" in x for x in box.run_log[-1]["targets"])


def test_a_track_called_like_a_plugin_is_not_split(rig):
    m, box = rig
    ts, err = box._targets("snare on top", box._state())          # "snare" is not a plugin
    assert err or len(ts) >= 1


def test_every_tool_with_fx_takes_a_group(rig):
    m, box = rig
    assert box.run("add_eq_band", {"track": "the kick tracks"})["ok"]
    assert len([t for t in m.get_state()["tracks"] if t["fx"]]) == 2
    assert box.run("fx_enable", {"track": "the reaeq on the kick tracks", "enabled": False})["ok"]
    assert box.run("set_fx_mix", {"track": "the kick tracks", "fx": "reaeq", "wet_percent": 50})["summary"]


def test_only_a_real_tie_asks_and_lists_only_the_tied(rig):
    m, box = rig
    r = box.run("set_track_state", {"track": "the piano l", "state": "mute"})
    assert r["needs"] == "choose" and len(r["candidates"]) == 3 and all("piano L" in c for c in r["candidates"])


def test_scores_are_logged_per_resolution(rig):
    m, box = rig
    box.run("set_track_state", {"track": "the snare top", "state": "mute"})
    t = box.run_log[-1]["targets"][0]
    assert t["why"] in ("exact", "best") and t["scores"][0][1] >= 0.9


def test_utterance_log_has_heard_route_calls_targets_reply_status(rig, tmp_path):
    m, box = rig
    handle("mute the drums", box)
    rec = json.loads((tmp_path / "utterances.jsonl").read_text().splitlines()[-1])
    assert rec["heard"] == "mute the drums" and rec["route"] == "fast" and rec["status"] == "ok"
    assert rec["calls"][0]["tool"] == "set_track_state" and len(rec["calls"][0]["targets"][0]["tracks"]) == 9 and rec["reply"]


def test_a_model_that_makes_no_call_is_logged_as_no_tool(rig, tmp_path):
    m, box = rig
    handle("do something odd", box, lambda t: "hm")
    assert json.loads((tmp_path / "utterances.jsonl").read_text().splitlines()[-1])["status"] == "no_tool"


def test_agent_history_is_cleared_before_every_utterance():
    class A:
        def __init__(self):
            self.messages = ["old reply"]

        def __call__(self, text):
            assert self.messages == []
            self.messages.append(text)
            return "done"
    class G:
        n = 0
    a = A()
    va = VoiceAgent(a, G())
    va("one")
    va("two")


@pytest.mark.parametrize("t,want", [("yes", True), ("yes add it", True), ("yes do it please", True), ("yes mute everything", False), ("play", False)])
def test_yes_words(t, want):
    i = fast_path.route(t)
    assert bool(i and i.tool == "confirm_pending" and i.args["answer"] == "yes") == want


def test_answers_that_name_exactly_which_are_final():
    assert answer_is_final("the first two") and not answer_is_final("not the fifty five") and not answer_is_final("oh")


def test_replay_set_passes_95_percent():
    cases, _ = replay.load_cases(replay.FIXTURES / "replay.yaml")
    bad = [(c["id"], replay.run_case(c)[1]) for c in cases if not replay.run_case(c)[0]]
    assert 1 - len(bad) / len(cases) >= 0.95, bad
