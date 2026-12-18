"""The 30 fixture commands. Tool level and fast-path level: no model, no REAPER."""
import time
from pathlib import Path

import pytest
import yaml

from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings
from reaper_voice.reaper_bridge.mock import MockReaperClient
from reaper_voice.router import fast_path
from reaper_voice.stt.normalize import normalize
from datetime import date

FIXTURES = yaml.safe_load((Path(__file__).parent / "fixtures" / "commands.yaml").read_text())
FAST = [f for f in FIXTURES if f["route"] == "fast"]


def match(expected, actual) -> bool:
    """expected is a subset of actual. Strings compare case-insensitively, lists as sets of strings."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and match(v, actual[k]) or (v is None and k not in actual)
                                                for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and sorted(map(str, expected)) == sorted(map(str, actual))
    if isinstance(expected, str):
        return isinstance(actual, str) and expected.lower() == actual.lower()
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        return isinstance(actual, (int, float)) and abs(expected - actual) < 1e-6
    return expected == actual


def new_box():
    m = MockReaperClient()
    import tempfile
    return m, Toolbox(m, Settings(state_dir=tempfile.mkdtemp()), today=lambda: date(2026, 12, 17))


def check(assertions, m):
    st = m.get_state()
    for a in assertions or []:
        if "track" in a:
            t = next(t for t in st["tracks"] if t["name"] == a["track"])
            assert match(a["equals"], t[a["field"]]), (a, t[a["field"]])
        elif "path" in a:
            cur = st
            for k in a["path"].split("."):
                cur = cur[int(k)] if isinstance(cur, list) else cur.get(k)
            assert match(a["equals"], cur), (a, cur)
        elif "armed_names" in a:
            assert match(a["armed_names"], [t["name"] for t in st["tracks"] if t["armed"]]), a
        elif "fx_param" in a:
            name, fx, param, val = a["fx_param"]
            t = next(t for t in m.s["tracks"] if t["name"] == name)
            f = next(f for f in t["fx"] if f["name"] == fx)
            assert abs(f["params"][param]["value"] - val) < 1e-6, f["params"][param]
        elif "other_fx_total" in a:
            assert sum(len(t["fx"]) for o in m.others for t in o["tracks"]) == a["other_fx_total"]
        elif "names_unchanged" in a:
            from reaper_voice.reaper_bridge.mock import DRUMS, REST
            assert [t["name"] for t in st["tracks"]] == ["Drums"] + DRUMS + REST
        elif "send" in a:
            src, dest, db = a["send"]
            t = next(t for t in st["tracks"] if t["name"] == src)
            d = next(t for t in st["tracks"] if t["name"] == dest)
            assert any(x["dest"] == d["guid"] and abs(x["db"] - db) < 1e-6 for x in t["sends"]), t["sends"]
        elif "fx_enabled" in a:
            name, fx, want = a["fx_enabled"]
            t = next(t for t in m.s["tracks"] if t["name"] == name)
            assert next(f for f in t["fx"] if f["name"] == fx).get("enabled", True) == want
        elif "no_fx_on" in a:
            assert next(t for t in m.s["tracks"] if t["name"] == a["no_fx_on"])["fx"] == []
        elif "sidechain" in a:
            tgt, trig, comp = a["sidechain"]
            t = next(t for t in m.s["tracks"] if t["name"] == tgt)
            k = next(t for t in m.s["tracks"] if t["name"] == trig)
            assert any(f["name"] == comp and f.get("sidechain") for f in t["fx"]) and t["nchan"] >= 4
            assert any(x["dest"] == t["guid"] and x["dst_chan"] == 2 for x in k["sends"])
        elif "names_start" in a:
            assert [t["name"] for t in st["tracks"]] == a["names_start"]
        else:
            raise AssertionError(f"unknown assertion {a}")


@pytest.mark.parametrize("fx", FIXTURES, ids=lambda f: f"{f['id']:02d}-{f['say'][:30]}")
def test_tool_level(fx):
    m, box = new_box()
    for s in fx.get("setup", []):
        assert box.run(s["tool"], s["args"]).get("ok") or s["tool"] == "organize_tracks" or s["tool"] == "record_control", s
    res = None
    for c in fx["calls"]:
        tool = c["tool"][0] if isinstance(c["tool"], list) else c["tool"]
        res = box.run(tool, c["args"])
    if "result" in fx:
        assert match(fx["result"], res), res
    if "summary_has" in fx:
        assert fx["summary_has"] in res["summary"]
    for a in fx.get("pairs_include", []):
        assert any(p[0] == a[0] and p[1] == a[1] for p in res["pairs"]), res["pairs"]
    for n in fx.get("pairs_exclude", []):
        assert all(p[0] != n for p in res["pairs"])
    check(fx.get("assert"), m)
    for s in fx.get("then", []):
        r = box.run(s["tool"], s["args"])
        assert r["ok"], r
    check(fx.get("assert_after"), m)


@pytest.mark.parametrize("fx", FAST, ids=lambda f: f"{f['id']:02d}-{f['say'][:30]}")
def test_fast_route(fx):
    t0 = time.perf_counter()
    intent = fast_path.route(normalize(fx["say"]))
    ms = (time.perf_counter() - t0) * 1000
    assert intent is not None, fx["say"]
    want = fx["calls"][0]
    tools = want["tool"] if isinstance(want["tool"], list) else [want["tool"]]
    assert intent.tool in tools
    assert match(want["args"], intent.args), intent
    assert ms < 5, f"route took {ms:.2f} ms"


@pytest.mark.parametrize("fx", [f for f in FIXTURES if f["route"] == "agent"], ids=lambda f: f"{f['id']:02d}")
def test_agent_fixtures_not_swallowed_by_fast_path(fx):
    """Commands that need the LLM must not be mis-routed by a too-greedy regex."""
    assert fast_path.route(normalize(fx["say"])) is None


def test_fast_path_end_to_end_yes_after_organize():
    """Fixture 26 then 27, spoken: organize asks, 'yes' applies via the fast path."""
    from reaper_voice.main import handle
    m, box = new_box()
    reply, _ = handle("organize the tracks", box, agent=None)  # no LLM: not routable
    assert "language model" in reply
    box.run("organize_tracks", {})
    reply, rec = handle("yes", box)
    assert reply.startswith("Organized")
    assert rec["route_ms"] < 5
