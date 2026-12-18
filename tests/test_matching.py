import pytest

from reaper_voice.matching.fx import resolve_fx
from reaper_voice.matching.projects import match_tracks
from reaper_voice.matching.tracks import resolve, role_of, tokens
from reaper_voice.reaper_bridge.mock import default_project, other_project

INSTALLED = ["ReaEQ", "ReaComp", "ReaGate", "ReaXcomp", "ReaVerbate", "ReaDelay", "ReaLimit", "ReaPitch"]


def names(r):
    return sorted(t["name"] for t in r.tracks)


@pytest.fixture
def tr(tracks):
    return tracks


def test_snare_top_never_returns_bottom(tr):
    r = resolve("snare top", tr)
    assert r.ok and names(r) == ["Snare Top"]
    assert resolve("snare bottom", tr).tracks[0]["name"] == "Snare Bottom"


def test_snare_alone_is_ambiguous(tr):
    r = resolve("snare", tr)
    assert r.status == "ambiguous" and {t["name"] for t in r.candidates} == {"Snare Top", "Snare Bottom"}


def test_abbreviations(tr):
    assert tokens("SN T") == ["snare", "top"]
    assert tokens("Snare_Top") == ["snare", "top"]
    assert tokens("OH L") == ["overhead", "l"]
    assert resolve("sn t", tr).tracks[0]["name"] == "Snare Top"
    assert resolve("the overhead left", tr).tracks[0]["name"] == "OH L"
    assert resolve("gtr right", tr).tracks[0]["name"] == "Gtr R"
    assert resolve("the keys track", tr).tracks[0]["name"] == "Keys"


def test_modifier_mismatch(tr):
    assert resolve("oh r", tr).tracks[0]["name"] == "OH R"
    assert resolve("kick out", tr).tracks[0]["name"] == "Kick Out"


def test_groups(tr):
    assert len(resolve("drums", tr).tracks) == 9 and resolve("drums", tr).group
    assert names(resolve("vocals", tr)) == ["BV 1", "Lead Vox"]
    assert names(resolve("overheads", tr)) == ["OH L", "OH R"]
    assert names(resolve("toms", tr)) == ["Tom 1", "Tom 2"]
    assert names(resolve("guitars", tr)) == ["Gtr L", "Gtr R"]


def test_group_without_folder():
    p = default_project(drum_folder=False)
    for i, t in enumerate(p["tracks"], 1):
        t["index"] = i
    assert len(resolve("drums", p["tracks"]).tracks) == 9


def test_none_gives_candidates(tr):
    r = resolve("xylophone", tr)
    assert r.status == "none"


def test_index_selected_all(tr):
    assert resolve("track 3", tr).tracks[0]["name"] == "Kick Out"
    assert resolve("3", tr).tracks[0]["index"] == 3
    assert resolve("track 99", tr).status == "none"
    assert resolve("selected", tr).status == "none"
    assert len(resolve("everything", tr).tracks) == len(tr)


def test_role_of():
    assert role_of("Lead Vox") == "vocals" and role_of("Reverb Bus") == "busses" and role_of("BV 1") == "vocals"
    assert role_of("Snare Top") == "drums" and role_of("Misc") is None


@pytest.mark.parametrize("q,want", [("reaeq", "ReaEQ"), ("re eq", "ReaEQ"), ("eq", "ReaEQ"), ("reaper eq", "ReaEQ"),
                                    ("compressor", "ReaComp"), ("reacomp", "ReaComp"), ("limiter", "ReaLimit"),
                                    ("reapitch", "ReaPitch"), ("VST: ReaEQ (Cockos)", "ReaEQ")])
def test_fx(q, want):
    assert resolve_fx(q, INSTALLED) == want


def test_fx_unknown():
    assert resolve_fx("flux capacitor", INSTALLED) is None


def test_project_matching():
    src = default_project()
    for i, t in enumerate(src["tracks"], 1):
        t["index"] = i
    for n in ("Kick In", "Snare Top", "Bass DI", "Lead Vox"):
        next(t for t in src["tracks"] if t["name"] == n)["fx"] = ["ReaEQ"]
    dst = other_project()
    for i, t in enumerate(dst["tracks"], 1):
        t["index"] = i
    acc, maybe, skipped, unmatched = match_tracks(src["tracks"], dst["tracks"])
    got = {(m.src["name"], m.dst["name"]) for m in acc}
    assert {("Kick In", "Kick"), ("Snare Top", "Snare"), ("Bass DI", "Bass"), ("Lead Vox", "Vox")} == got


def test_project_matching_skips_existing_fx():
    src = default_project()
    next(t for t in src["tracks"] if t["name"] == "Bass DI")["fx"] = ["ReaEQ"]
    dst = other_project()
    next(t for t in dst["tracks"] if t["name"] == "Bass")["fx"] = ["ReaComp"]
    acc, _, skipped, _ = match_tracks(src["tracks"], dst["tracks"])
    assert not acc and len(skipped) == 1
    acc, _, skipped, _ = match_tracks(src["tracks"], dst["tracks"], replace_existing=True)
    assert len(acc) == 1
