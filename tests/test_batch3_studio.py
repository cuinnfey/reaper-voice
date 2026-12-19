"""Batch 3 part B: the confirm rule, the refusals, and the grammar (mock REAPER, no LLM)."""
import tempfile
from datetime import date

import pytest

from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings
from reaper_voice.reaper_bridge.mock import MockReaperClient
from reaper_voice.router import fast_path
from reaper_voice.stt.normalize import normalize


def box():
    m = MockReaperClient()
    return m, Toolbox(m, Settings(state_dir=tempfile.mkdtemp()), today=lambda: date(2026, 12, 18))


def writes(m):
    return [w[0] for w in m.writes]


@pytest.mark.parametrize("tool,args,setup", [
    ("remove", {"what": "plugin", "track": "keys", "fx": "reacomp"}, [("add_fx", {"track": "Keys", "fx_name": "reacomp"})]),
    ("remove", {"what": "track", "track": "keys"}, []),
    ("take_action", {"action": "delete_active", "track": "kick in"}, []),
    ("take_action", {"action": "crop", "track": "kick in"}, []),
    ("set_automation_mode", {"mode": "write", "track": "keys"}, []),
    ("set_automation_mode", {"mode": "latch", "track": "keys"}, []),
])
def test_destructive_tools_write_nothing_before_the_yes(tool, args, setup):
    m, b = box()
    for t, a in setup:
        b.run(t, a)
    m.s["items"] = [{"guid": "{I1}", "track": next(t["guid"] for t in m.s["tracks"] if t["name"] == "Kick In"), "pos": 0.0, "len": 5.0, "takes": 2}]
    before = len(m.writes)
    r = b.run(tool, args)
    assert r["needs"] == "confirm", r
    assert len(m.writes) == before                                  # the plan wrote nothing
    assert b.run("confirm_pending", {"answer": "no"})["ok"] and len(m.writes) == before
    b.run(tool, args)
    assert b.run("confirm_pending", {"answer": "yes"})["ok"] and len(m.writes) == before + 1


def test_folder_parent_refused_unless_its_tracks_are_named():
    m, b = box()
    r = b.run("remove", {"what": "track", "track": "track 1"})            # "Drums", the folder parent
    assert not r["ok"] and "folder with" in r["summary"] and not m.writes
    r = b.run("remove", {"what": "track", "track": "track 1", "and_children": True})
    assert r["needs"] == "confirm" and "Drums" in r["summary"]
    b.run("confirm_pending", {"answer": "yes"})
    assert [t["name"] for t in m.s["tracks"]][0] != "Drums" and len(m.s["tracks"]) == 8


def test_deleting_a_folders_closing_track_keeps_the_folder_closed():
    m, b = box()
    last = next(t for t in m.s["tracks"] if t["depth"] == -1)
    b.run("remove", {"what": "track", "track": f"guid:{last['guid']}"})
    b.run("confirm_pending", {"answer": "yes"})
    assert sum(t["depth"] for t in m.s["tracks"]) == 0


def test_nothing_changes_while_recording():
    m, b = box()
    m.s["transport"] = "recording"
    for tool, args in [("remove", {"what": "track", "track": "keys"}), ("set_input", {"track": "keys", "monitor": "on"}),
                       ("record_mode", {"mode": "normal"}), ("take_action", {"action": "next"}), ("set_tempo", {"bpm": 100}),
                       ("set_automation_mode", {"mode": "read", "track": "keys"})]:
        assert not b.run(tool, args)["ok"], tool
    assert not m.writes


def test_tempo_asks_only_over_five_bpm_with_audio():
    m, b = box()
    m.s["items"] = [{"guid": "{I1}", "track": m.s["tracks"][1]["guid"], "pos": 0.0, "len": 5.0}]
    assert b.run("set_tempo", {"bpm": 124})["ok"]                         # +4 from 120: no ask
    assert b.run("set_tempo", {"bpm": 100})["needs"] == "confirm"
    assert b.run("set_tempo", {"time_sig": "7/8"})["summary"].endswith("7/8.")


def test_bad_tempo_and_signature_are_refused_by_the_tool():
    m, b = box()
    assert "between 20 and 400" in b.run("set_tempo", {"bpm": 900})["summary"]
    assert "time signature" in b.run("set_tempo", {"time_sig": "5/7"})["summary"]


@pytest.mark.parametrize("said,tool", [
    ("remove the h eq from the kick tracks", "remove"), ("delete the junk track", "remove"), ("put kick in on input 3", "set_input"),
    ("punch in", "record_mode"), ("next take", "take_action"), ("make a region called a from bar 1 to bar 2", "manage_marker"),
    ("set the tempo to 100", "set_tempo"), ("latch the drums", "set_automation_mode"),
])
def test_fast_path_reaches_the_new_tools(said, tool):
    assert fast_path.route(normalize(said)).tool == tool


def test_old_phrases_still_go_where_they_went():
    assert fast_path.route("delete the high pass on kick in").tool == "remove_filter"
    assert fast_path.route("delete the last recording") is None
    assert fast_path.route("mute the snare").tool == "set_track_state"
    assert fast_path.route("tempo").tool == "get_tempo"


def test_model_tool_lists_stay_small():
    from reaper_voice.agent import reaper_agent as ra
    assert len(ra.CORE_TOOLS) <= 22 and len(ra.STUDIO_TOOLS) <= 9 and "remove" in ra.CORE_TOOLS
    assert ra.STUDIO_RE.search("set the tempo to 90") and not ra.STUDIO_RE.search("which input is the kick on")
