"""Batch 3 part C: the confirm rule, caps, refusals and the grammar (mock REAPER, no LLM)."""
import tempfile
from datetime import date

import numpy as np
import pytest
import soundfile as sf

from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings
from reaper_voice.reaper_bridge.mock import MockReaperClient
from reaper_voice.router import fast_path
from reaper_voice.stt.normalize import normalize


def box():
    m = MockReaperClient()
    return m, Toolbox(m, Settings(state_dir=tempfile.mkdtemp()), today=lambda: date(2026, 12, 18))


@pytest.mark.parametrize("tool,args", [
    ("master_control", {"action": "mute"}),
    ("create_cue_mix", {"name": "Singer", "sources": "keys"}),
    ("freeze_tracks", {"mode": "stereo", "track": "keys"}),
    ("freeze_tracks", {"mode": "unfreeze", "track": "keys"}),
    ("use_template", {"kind": "track_template", "name": "Drums"}),
])
def test_confirm_tools_write_nothing_before_the_yes(tool, args):
    m, b = box()
    m.s["templates"], m.s["track_templates"] = ["Tracking"], ["Drums"]
    n = len(m.writes)
    assert b.run(tool, args)["needs"] == "confirm" and len(m.writes) == n
    assert b.run("confirm_pending", {"answer": "no"})["ok"] and len(m.writes) == n
    b.run(tool, args)
    assert b.run("confirm_pending", {"answer": "yes"})["ok"] and len(m.writes) == n + 1


def test_item_cap_and_units():
    m, b = box()
    for _ in range(201):
        m.add_item("Keys", "", length=1.0)
    assert b.run("edit_items", {"action": "nudge", "track": "keys", "amount": 5})["needs"] == "confirm"
    b.run("confirm_pending", {"answer": "no"})
    r = b.run("edit_items", {"action": "nudge", "track": "keys", "amount": 1, "unit": "furlongs"})
    assert not r["ok"] and not m.writes
    assert not b.run("edit_items", {"action": "nudge", "track": "keys"})["ok"]           # no amount: asks how far
    assert not b.run("edit_items", {"action": "fade", "track": "keys"})["ok"]            # no length: asks


def test_master_moves_at_most_six_db_and_never_changes_while_recording():
    m, b = box()
    assert not b.run("master_control", {"action": "change", "db": -7})["ok"] and not m.writes
    assert b.run("master_control", {"action": "change", "db": -6})["ok"]
    assert not b.run("master_control", {"action": "volume", "db": -20})["ok"]
    m.s["transport"] = "recording"
    assert not b.run("master_control", {"action": "change", "db": -1})["ok"]
    assert b.run("master_control", {"action": "read"})["ok"]                             # reading is always fine


def test_freeze_needs_a_saved_project_and_a_stopped_transport():
    m, b = box()
    m.s["project"]["path"] = "Untitled"
    assert "no file yet" in b.run("freeze_tracks", {"mode": "stereo", "track": "keys"})["summary"]
    m2, b2 = box()
    m2.s["transport"] = "playing"
    assert not b2.run("freeze_tracks", {"mode": "stereo", "track": "keys"})["ok"] and not m2.writes


def test_templates_never_replace_the_open_project():
    m, b = box()
    m.s["templates"] = ["Tracking"]
    r = b.run("use_template", {"kind": "project_template", "name": "tracking"})
    assert r["ok"] and "new tab" in r["summary"] and m.s["tabs_opened"] == 1
    assert [w[0] for w in m.writes] == ["template_open"]


def wav(tmp, name, db):
    t = np.arange(48000) / 48000
    p = f"{tmp}/{name}.wav"
    sf.write(p, (10 ** (db / 20) * np.sin(2 * np.pi * 220 * t)).astype("float32"), 48000, subtype="FLOAT")
    return p


def test_level_checks_read_only_and_rank_by_peak(tmp_path):
    m, b = box()
    m.add_item("Keys", wav(tmp_path, "k", 0.4), length=1.0)
    m.add_item("Bass DI", wav(tmp_path, "b", -9.0), length=1.0)
    m.add_item("Room", wav(tmp_path, "r", -100.0), length=1.0)
    assert "1 track clips: Keys" in b.run("check_levels", {"what": "clipping"})["summary"]
    assert b.run("check_levels", {"what": "peaks"})["summary"].startswith("Loudest peaks: Keys +0.4 dB, Bass DI -9.0 dB")
    assert "silent track: Room" in b.run("check_levels", {"what": "silence"})["summary"]
    assert "LUFS" in b.run("check_levels", {"what": "loudness", "track": "bass di"})["summary"]
    assert not m.writes


@pytest.mark.parametrize("said,tool", [
    ("nudge the snare 10 ms late", "edit_items"), ("crossfade these", "edit_items"), ("master down 1 db", "master_control"),
    ("make a headphone mix for the drummer from the drums", "create_cue_mix"), ("next tab", "use_template"),
    ("freeze the vocals", "freeze_tracks"), ("is anything clipping", "check_levels"), ("how loud is the vocal", "check_levels"),
])
def test_fast_path_reaches_the_new_tools(said, tool):
    assert fast_path.route(normalize(said)).tool == tool


def test_old_phrases_still_go_where_they_went():
    assert fast_path.route("mute the snare").tool == "set_track_state"
    assert fast_path.route("turn the snare up 3 db").tool == "adjust_volume_db"
    assert fast_path.route("move the high pass up a bit").tool == "set_fx_param"


def test_model_tool_lists_stay_small():
    from reaper_voice.agent import reaper_agent as ra
    assert len(ra.CORE_TOOLS) <= 22 and len(ra.SESSION_TOOLS) <= 8 and len(ra.ITEMS_TOOLS) <= 5
    assert ra.ITEMS_RE.search("is anything clipping") and not ra.ITEMS_RE.search("add reverb to the vocals")
    assert ra.SESSION_RE.search("freeze the guitars")
