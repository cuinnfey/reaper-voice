"""Batch 3 part A: spoken plugin-setting words, the verb model and the fast-path grammar (mock REAPER, no LLM)."""
import tempfile
from datetime import date

import pytest

from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings
from reaper_voice.matching import params as P
from reaper_voice.reaper_bridge.mock import MockReaperClient
from reaper_voice.router import fast_path
from reaper_voice.stt.normalize import normalize

HEQ = ["Bypass", "Input Left/M", "Output Left", "Output Right", "Wet", "Analyzer On/Off", "HP Freq", "LF Gain", "LMF Gain", "LMF Freq", "HMF Gain", "HF Shape"]


def box_with(**fx):
    m = MockReaperClient()
    b = Toolbox(m, Settings(state_dir=tempfile.mkdtemp()), today=lambda: date(2026, 12, 18))
    for track, plug in fx.items():
        b.run("add_fx", {"track": track, "fx_name": plug})
    return m, b


def value(m, track, plug, param):
    t = next(t for t in m.s["tracks"] if t["name"] == track)
    return next(f for f in t["fx"] if f["name"].startswith(plug))["params"][param]["value"]


def test_resolve_plugin_band_generic_and_unknown():
    assert P.resolve("H-EQ Stereo", "low mid gain", HEQ).names == ["LMF Gain"]
    assert P.resolve("H-EQ Stereo", "output", HEQ).names == ["Output Left", "Output Right"]       # one word, both channels
    assert P.resolve("ReaComp", "threshold", ["Thresh", "Ratio"]).names == ["Thresh"]
    assert P.resolve("Something", "ratio", ["Comp Ratio", "Gain"]).names == ["Comp Ratio"]         # generic word over live names
    assert P.resolve("Something", "ratio", ["Gain", "Mix"]) is None                                # never guessed
    assert P.resolve("H-EQ Stereo", "gain", HEQ).how == "which_band"                               # five bands have a gain


def test_table_name_missing_on_the_plugin_falls_through_not_fails():
    assert P.resolve("H-EQ Stereo", "analyzer", ["Wet"]) is None


def test_numbers_and_units():
    assert [P.parse_number(x) for x in ("-18", "4 to 1", "4:1", "eighteen", "nope")] == [-18.0, 4.0, 4.0, 18.0, None]
    assert P.to_display_unit(1.5, "khz", "hz") == 1500 and P.to_display_unit(0.3, "s", "ms") == 300 and P.to_display_unit(300, "ms", "s") == 0.3
    assert P.display_unit("1.5 kHz") == "hz" and P.display_unit("-3.00 dB") == "db" and P.display_unit("50 %") == "percent"


@pytest.mark.parametrize("said,tool,args", [
    ("turn the threshold up 3 db on the snare", "plugin_setting", {"param": "threshold", "verb": "up", "amount": 3.0, "unit": "db", "track": "snare"}),
    ("turn the snare up 3 db", "adjust_volume_db", {"targets": "snare", "delta_db": 3.0}),                          # a track name is not a setting
    ("a bit more attack", "plugin_setting", {"param": "attack", "verb": "up", "size": "bit"}),
    ("set the ratio to four to one", "plugin_setting", {"param": "ratio", "verb": "set", "amount": 4.0}),
    ("attack 10 milliseconds on the snare", "plugin_setting", {"param": "attack", "verb": "set", "amount": 10.0, "unit": "ms", "track": "snare"}),
    ("set the high pass to 80 hertz", "set_fx_param", {"param": "high pass", "value": 80.0, "unit": "hz"}),        # filters keep their own path
    ("show the mixer", "show_view", {"what": "mixer", "state": "show"}),
    ("close all plugin windows", "show_view", {"what": "fx_windows", "state": "hide"}),
    ("turn the compressor off on the vocals", "plugin_setting", {"fx": "compressor", "verb": "off", "track": "vocals"}),
    ("a b the compressor on the vocals", "browse_presets", {"action": "ab", "fx": "compressor", "track": "vocals"}),
])
def test_fast_path_grammar(said, tool, args):
    i = fast_path.route(normalize(said))
    assert i and i.tool == tool and all(i.args.get(k) == v for k, v in args.items()), i


def test_volume_and_unknown_words_are_not_swallowed():
    assert fast_path.route("turn the keys up 3 db").tool == "adjust_volume_db"
    assert fast_path.route("make the foo bar 3 db louder") is None


def test_up_down_set_reset_use_the_plugins_own_units():
    m, b = box_with(Keys="reacomp")
    r = b.run("plugin_setting", {"track": "keys", "param": "threshold", "verb": "down", "amount": 3, "unit": "db"})
    assert r["ok"] and value(m, "Keys", "ReaComp", "Thresh") == -23.0 and "-20.00 dB to -23.00 dB" in r["summary"]
    b.run("plugin_setting", {"track": "keys", "param": "attack", "verb": "up", "size": "lot"})
    assert value(m, "Keys", "ReaComp", "Attack") == 25.0                      # ms steps multiply: 10 x 2.5
    b.run("plugin_setting", {"track": "keys", "param": "release", "verb": "set", "amount": 0.3, "unit": "s"})
    assert value(m, "Keys", "ReaComp", "Release") == 300.0                    # the plugin shows ms: 0.3 s is converted
    b.run("plugin_setting", {"track": "keys", "param": "ratio", "verb": "up", "amount": 3})
    assert value(m, "Keys", "ReaComp", "Ratio") == 7.0
    assert b.run("plugin_setting", {"track": "keys", "param": "ratio", "verb": "reset"})["ok"]     # no table default: the value it had when first touched
    assert value(m, "Keys", "ReaComp", "Ratio") == 4.0


def test_negative_amount_flips_the_verb_and_clamps_to_the_range():
    m, b = box_with(Keys="reacomp")
    b.run("plugin_setting", {"track": "keys", "param": "threshold", "verb": "up", "amount": -5, "unit": "db"})
    assert value(m, "Keys", "ReaComp", "Thresh") == -25.0
    b.run("plugin_setting", {"track": "keys", "param": "threshold", "verb": "up", "amount": 500, "unit": "db"})
    assert value(m, "Keys", "ReaComp", "Thresh") == 0.0                       # max of the range


def test_unknown_setting_lists_nothing_it_made_up():
    m, b = box_with(Keys="reacomp")
    r = b.run("plugin_setting", {"track": "keys", "param": "width", "verb": "up"})
    assert not r["ok"] and "no width setting" in r["summary"]


def test_filter_words_go_to_the_filter_code():
    m, b = box_with(**{"Snare Top": "h-eq"})
    r = b.run("plugin_setting", {"track": "snare top", "param": "high pass freq", "verb": "set", "amount": 100, "unit": "hz"})
    assert r["ok"] and value(m, "Snare Top", "H-EQ", "HP Freq") == 100.0
    b.run("plugin_setting", {"track": "snare top", "param": "high pass freq", "verb": "up", "size": "bit"})
    assert round(value(m, "Snare Top", "H-EQ", "HP Freq"), 3) == 110.0


def test_recording_blocks_changes_but_not_views():
    m, b = box_with(Keys="reacomp")
    m.s["transport"] = "recording"
    assert b.run("plugin_setting", {"track": "keys", "param": "ratio", "verb": "up"})["needs"] == "stop_recording"
    assert b.run("plugin_setting", {"track": "keys", "fx": "compressor", "verb": "show"})["ok"]


def test_view_ops_are_not_in_the_model_tools():
    from reaper_voice.agent import reaper_agent as ra
    assert "plugin_setting" in ra.CORE_TOOLS and "show_view" not in ra.LLM_TOOLS
    assert not {"set_fx_param", "fx_enable", "set_fx_mix"} & set(ra.LLM_TOOLS)
    assert len(ra.CORE_TOOLS) <= 22 and len(ra.EXTRA_TOOLS) <= 11
