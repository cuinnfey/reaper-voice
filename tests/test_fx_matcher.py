"""Plugin matcher against a frozen list built from research/plugins.json (4410 raw FX strings, all formats).
The list is a reconstruction, not a dump from REAPER: see tests/fixtures/fx_list.json notes in BATCH1_DONE.md."""
import json
from pathlib import Path

import pytest

from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings
from reaper_voice.matching.fx import Catalog, parse_entry, resolve_fx, resolve_fx_entry, spoken_numbers
from reaper_voice.reaper_bridge.mock import MockReaperClient

RAW = json.loads((Path(__file__).parent / "fixtures" / "fx_list.json").read_text())


@pytest.fixture(scope="module")
def cat():
    return Catalog([parse_entry(r) for r in RAW], arm64=True)


def raw_of(q, cat, track=None, ch=None, style="taste"):
    r = resolve_fx_entry(q, cat, track, ch, style)
    return r.entry.raw if r.entry else None


def test_parse_variants_and_formats():
    e = parse_entry("AU: H-EQ (m) (Waves)")
    assert (e.base, e.variant, e.format, e.vendor) == ("H-EQ", "mono", "AU", "Waves")
    e = parse_entry("VST3: H-EQ Mono/Stereo (Waves)")
    assert (e.base, e.variant) == ("H-EQ", "ms")
    e = parse_entry("VST: UAD UA 1176LN Rev E (Universal Audio, Inc.) (Universal Audio, Inc.)")
    assert e.base == "UAD UA 1176LN Rev E" and e.format == "VST"
    assert parse_entry("VST: H-EQ Mono (Waves)").intel_only          # Waves VST2 is x86_64 only
    assert parse_entry("VST3: Ozone 9 Dynamic EQ (iZotope, Inc.)").intel_only
    assert parse_entry("ReaEQ").format is None and parse_entry("JS: Volume Adjustment").format == "JS"


def test_name_matches_what_a_track_shows():
    """The clean name must equal the Lua clean_fx_name rule, or 'already on the track' checks fail."""
    assert parse_entry("VST3: Pro-Q 3 (FabFilter)").name == "Pro-Q 3"
    assert parse_entry("AU: H-EQ (m) (Waves)").name == "H-EQ (m)"


def test_formats_are_kept_and_prefer_rule(cat):
    key = parse_entry("VST3: Pro-Q 3 (FabFilter)").key
    assert {e.format for e in cat.groups[key]} >= {"VST3", "AU"}
    assert raw_of("pro q", cat) == "VST3: Pro-Q 3 (FabFilter)"                       # VST3 > AU > VST
    assert raw_of("au pro q", cat) == "AU: Pro-Q 3 (FabFilter)"                      # spoken format wins
    assert raw_of("fabfilter pro q", cat) == "VST3: Pro-Q 3 (FabFilter)"             # the VST2 name joins the same group


def test_intel_only_is_last_on_arm_first_is_ignored_on_intel():
    es = [parse_entry(r) for r in ("VST: H-EQ Mono (Waves)", "AU: H-EQ (m) (Waves)")]
    assert Catalog(es, arm64=True).pick("h eq", "mono").format == "AU"
    assert Catalog(es, arm64=False).pick("h eq", "mono").format == "AU"               # AU still ranks above VST2
    only = Catalog([parse_entry("VST3: Ozone 9 (iZotope, Inc.)"), parse_entry("VST: Ozone 9 (iZotope, Inc.)")], arm64=True)
    assert only.pick("ozone 9").format == "VST3"


def test_variants_stay_distinct_and_follow_the_track(cat):
    assert raw_of("h eq", cat, "Kick In") == "VST3: H-EQ Mono (Waves)"
    assert raw_of("h eq", cat, "Keys") == "VST3: H-EQ Stereo (Waves)"
    assert raw_of("h eq", cat, "OH L") == "VST3: H-EQ Stereo (Waves)"                 # overhead is a pair
    assert raw_of("h eq", cat, "Reverb Bus") == "VST3: H-EQ Stereo (Waves)"
    assert raw_of("h eq", cat) == "VST3: H-EQ Stereo (Waves)"                         # unknown: Stereo
    assert raw_of("h eq", cat, "Keys", ch=1) == "VST3: H-EQ Mono (Waves)"             # channel count beats the name
    assert raw_of("h eq", cat, "Kick In", ch=2) == "VST3: H-EQ Stereo (Waves)"
    assert raw_of("h eq stereo", cat, "Kick In") == "VST3: H-EQ Stereo (Waves)"       # spoken wins


def test_old_collision_is_gone(cat):
    """_norm used to map H-EQ (m) and H-EQ (s) to one key. Now every (base, variant) is its own entry."""
    keys = {(e.key, e.variant, e.format) for e in cat.entries if e.base == "H-EQ"}
    assert len(keys) == len([e for e in cat.entries if e.base == "H-EQ"]) == 6


@pytest.mark.parametrize("q,want", [
    ("1176", "VST3: UAD UA 1176LN Rev E (Universal Audio)"),
    ("eleven seventy six", "VST3: UAD UA 1176LN Rev E (Universal Audio)"),
    ("la 2a", "VST3: UAD Teletronix LA-2A Legacy (Universal Audio)"),
    ("l a two a", "VST3: UAD Teletronix LA-2A Legacy (Universal Audio)"),
    ("autotune", "VST3: UAD Antares Auto-Tune Realtime (Universal Audio)"),
    ("saturn", "VST3: Saturn 2 (FabFilter)"),
    ("pro q 3", "VST3: Pro-Q 3 (FabFilter)"),
    ("gatelab", "VST3: Gatelab (Audiomodern)"),
    ("tonegate", "JS: Tone Gate"),
    ("hq", "VST3: H-EQ Stereo (Waves)"),
    ("uad 1176", "VST3: UAD UA 1176LN Rev E (Universal Audio)"),
])
def test_wrong_answers_from_the_old_matcher_are_fixed(cat, q, want):
    assert raw_of(q, cat) == want


def test_short_and_unknown_queries_do_not_guess(cat):
    r = resolve_fx_entry("cla", cat)
    assert r.entry is None
    assert r.candidates and all(c.startswith("CLA") for c in r.candidates)
    assert raw_of("flux capacitor", cat) is None
    assert raw_of("l", cat) is None


def test_category_defaults_use_the_users_plugins_and_fall_back(cat):
    assert raw_of("eq", cat) == "VST3: Pro-Q 3 (FabFilter)"
    assert raw_of("compressor", cat) == "VST3: UAD UA 1176LN Rev E (Universal Audio)"
    assert raw_of("compressor", cat, "Lead Vox") == "VST3: UAD Teletronix LA-2A Legacy (Universal Audio)"   # by role
    assert raw_of("reverb", cat) == "VST3: UAD Capitol Chambers (Universal Audio)"
    assert raw_of("eq", cat, style="stock") == "VST: ReaEQ (Cockos)"
    assert raw_of("limiter", cat, style="stock") == "VST: ReaLimit (Cockos)"
    stock_only = Catalog([parse_entry(r) for r in ("VST: ReaEQ (Cockos)", "VST: ReaComp (Cockos)")], arm64=True)
    assert raw_of("eq", stock_only) == "VST: ReaEQ (Cockos)"                           # nothing of yours installed: stock


def test_spoken_numbers():
    assert spoken_numbers("eleven seventy six") == "1176"
    assert spoken_numbers("seventy six") == "76"
    assert spoken_numbers("l two") == "l 2"
    assert spoken_numbers("pro q 3") == "pro q 3"


def test_old_api_still_works():
    inst = ["ReaEQ", "ReaComp", "ReaGate"]
    assert resolve_fx("eq", inst) == "ReaEQ" and resolve_fx("VST: ReaEQ (Cockos)", inst) == "ReaEQ"
    assert resolve_fx("flux capacitor", inst) is None


# ---- through the Toolbox, with a mock that lists raw strings ----
def box_with(raws, **tweak):
    m = MockReaperClient()
    m.installed = raws
    for k, v in tweak.items():
        setattr(m, k, v)
    return m, Toolbox(m, Settings())


def test_add_fx_inserts_the_explicit_format_string():
    m, box = box_with(["VST3: Pro-Q 3 (FabFilter)", "AU: Pro-Q 3 (FabFilter)", "VST: ReaEQ (Cockos)"])
    r = box.run("add_fx", {"track": "Keys", "fx_name": "pro q"})
    assert r["ok"] and r["format"] == "VST3" and m.writes[-1][1]["fx"] == "VST3: Pro-Q 3 (FabFilter)"
    assert [t for t in m.get_state()["tracks"] if t["name"] == "Keys"][0]["fx"] == ["Pro-Q 3"]


def test_add_fx_picks_mono_from_channel_count_when_unspoken():
    m, box = box_with(["VST3: H-EQ Mono (Waves)", "VST3: H-EQ Stereo (Waves)"])
    keys = next(t for t in m.s["tracks"] if t["name"] == "Keys")
    keys["channels"] = 1
    assert box.run("add_fx", {"track": "Keys", "fx_name": "h eq"})["fx"] == "H-EQ Mono"
    keys["channels"] = None
    assert box.run("add_fx", {"track": "Keys", "fx_name": "h eq"})["fx"] == "H-EQ Stereo"        # name says keys: stereo


def test_add_fx_ambiguous_and_ask_first():
    m, box = box_with(["VST3: CLA-76 (Waves)", "VST3: CLA-2A (Waves)", "VST3: Ozone 9 (iZotope, Inc.)"])
    r = box.run("add_fx", {"track": "Keys", "fx_name": "cla"})
    assert r["needs"] == "choose" and "CLA-76" in r["candidates"]
    r = box.run("add_fx", {"track": "Keys", "fx_name": "ozone"})
    assert r["needs"] == "confirm"
    assert box.run("confirm_pending", {"answer": "yes"})["ok"]


def test_add_fx_reports_an_offline_plugin():
    m, box = box_with(["VST3: Pro-Q 3 (FabFilter)"])
    orig = m._op_add_fx
    m._op_add_fx = lambda a: {**orig(a), "result": {**orig(a)["result"], "offline": True}}
    r = box.run("add_fx", {"track": "Keys", "fx_name": "pro q"})
    assert not r["ok"] and "offline" in r["summary"]


def test_set_fx_param_never_asks_for_the_full_param_list():
    m, box = box_with(["VST: ReaComp (Cockos)"])
    box.run("add_fx", {"track": "Keys", "fx_name": "reacomp"})
    m.param_reads.clear()
    r = box.run("set_fx_param", {"track": "Keys", "fx": "reacomp", "param": "ratio", "value": 6})
    assert r["ok"], r
    assert m.param_reads == [("ReaComp", True, None), ("ReaComp", None, ["Ratio"])]      # names, then only the matched one


def test_set_fx_param_finds_h_eq_variant_by_base_name():
    m, box = box_with(["VST3: H-EQ Mono (Waves)", "VST3: H-EQ Stereo (Waves)"])
    box.run("add_fx", {"track": "Kick In", "fx_name": "h eq"})
    t = next(t for t in m.s["tracks"] if t["name"] == "Kick In")
    t["fx"][0]["params"] = {"Gain": {"value": 0.0, "min": -18, "max": 18}}
    assert box.run("set_fx_param", {"track": "Kick In", "fx": "h eq", "param": "gain", "value": 3})["ok"]
    assert t["fx"][0]["params"]["Gain"]["value"] == 3
