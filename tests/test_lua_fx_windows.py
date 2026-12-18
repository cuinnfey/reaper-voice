"""Batch FX adds must not leave plugin windows open (fake REAPER with 'Auto-float newly created FX windows' on)."""
import pytest

from lua_harness import LuaBridge

pytest.importorskip("lupa")


def setup(tmp_path, **opts):
    b = LuaBridge(tmp_path, autofloat=True, **opts)
    b.tracks("Kick", "Snare", "Tom")
    return b, [t["guid"] for t in b.state()["tracks"]]


def floating(b):
    return [(t.props.P_NAME, i) for t in b.R.projects[1].tracks.values() for i, f in enumerate(t.fx.values()) if f.float]


def shows(b):
    return [list(c.values()) for c in (b.R.show_calls or {}).values()]


def test_batch_never_closes_every_new_window(tmp_path):
    b, gs = setup(tmp_path)
    for g in gs:
        b.ok("add_fx", {"guid": g, "fx": "ReaEQ", "fx_window": "never"})
    assert floating(b) == []
    assert len(shows(b)) == 3 and all(c[1] == 2 for c in shows(b))   # one hide-floating per insert, nothing else


def test_reaper_mode_keeps_reapers_own_behaviour(tmp_path):
    b, gs = setup(tmp_path)
    b.ok("add_fx", {"guid": gs[0], "fx": "ReaEQ"})
    b.ok("add_fx", {"guid": gs[1], "fx": "ReaEQ", "fx_window": "reaper"})
    assert len(floating(b)) == 2 and not shows(b)


def test_never_leaves_a_window_the_owner_had_open(tmp_path):
    b, gs = setup(tmp_path)
    b.ok("add_fx", {"guid": gs[0], "fx": "ReaComp"})                       # window opens (owner's, pre-existing)
    kick = next(t for t in b.R.projects[1].tracks.values() if t.props.P_NAME == "Kick")
    b.ok("add_fx", {"guid": gs[0], "fx": "ReaEQ", "fx_window": "never", "position": "start"})
    assert [f.name for f in kick.fx.values()] == ["ReaEQ", "ReaComp"]
    assert [f.float for f in kick.fx.values()] == [None, True]                      # new one closed, old one still open


def test_never_closes_a_chain_it_opened_but_not_an_open_one(tmp_path):
    b = LuaBridge(tmp_path, autochain=True)
    (k,) = b.tracks("Kick")
    g = b.state()["tracks"][0]["guid"]
    b.ok("add_fx", {"guid": g, "fx": "ReaEQ", "fx_window": "never"})
    assert k.chain_vis is None and len(shows(b)) == 1 and shows(b)[0][1] == 0
    k.chain_vis = 0                                                        # owner opens the chain
    b.ok("add_fx", {"guid": g, "fx": "ReaComp", "fx_window": "never"})
    assert k.chain_vis is not None                                         # left alone


def test_always_floats_and_open_ui_wins(tmp_path):
    b = LuaBridge(tmp_path)
    b.tracks("Kick", "Snare")
    g = [t["guid"] for t in b.state()["tracks"]]
    b.ok("add_fx", {"guid": g[0], "fx": "ReaEQ", "fx_window": "always"})
    assert len(floating(b)) == 1
    (tmp_path / "x").mkdir()
    b2 = LuaBridge(tmp_path / "x", autofloat=True)
    b2.tracks("Kick")
    g2 = b2.state()["tracks"][0]["guid"]
    b2.ok("add_fx", {"guid": g2, "fx": "ReaEQ", "fx_window": "never", "open_ui": True})
    assert len(floating(b2)) == 1                                          # asked for explicitly


def test_setup_sidechain_adds_its_compressor_without_a_window(tmp_path):
    b, gs = setup(tmp_path)
    b.ok("setup_sidechain", {"trigger": gs[0], "target": gs[1], "fx": "ReaComp"})
    assert floating(b) == []
