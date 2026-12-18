"""smoke --auto against the mock: refuses on a real session, reports PASS/FAIL from read-back, undoes each step."""
import argparse

import pytest

from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings
from reaper_voice.reaper_bridge import smoke, smoke_auto
from reaper_voice.reaper_bridge.mock import MockReaperClient, _track, default_project

NS = argparse.Namespace(kick="Kick", snare="Snare", bass="Bass", keys="Keys", reverb="Reverb", lead="Lead Vox", double="BV 1",
                        ref="Snare Top", mic="Snare Bottom", midi="Drums MIDI", stereo="Gtr Room")


def rig(tmp_path, name="voice-test-1"):
    p = default_project(name=name, drum_folder=False)
    p["tracks"] = [_track(n) for n in ("Kick", "Snare", "Bass", "Keys", "Reverb")]
    m = MockReaperClient(p)
    m.s["render"]["strings"]["RENDER_FILE"] = str(tmp_path / "Renders")
    m.write_render_files = True
    box = Toolbox(m, Settings(state_dir=str(tmp_path / "state")))
    box._exists = lambda x: x in m.s["files"]
    return m, box


def test_refuses_on_a_real_session(tmp_path, capsys):
    m, box = rig(tmp_path, "My Song")
    cat = smoke.all_steps(NS)
    assert smoke_auto.run_auto(box, [cat[2]], cat, NS) == 2 and not m.writes
    assert "voice-test" in capsys.readouterr().err
    for ok in ("voice-test-2", "Untitled", "untitled"):
        assert smoke_auto.project_ok(ok)
    assert not smoke_auto.project_ok("Song voice-test")


def test_batch1_and_2a_pass_and_everything_is_undone(tmp_path):
    m, box = rig(tmp_path)
    cat = smoke.all_steps(NS)
    items = [cat[n] for n in sorted(cat) if n < 60 and n not in (*range(37, 41), 56)]    # 37-40 need the real Waves/FabFilter plugins
    lines = []
    rc = smoke_auto.run_auto(box, items, cat, NS, out=lines.append)
    text = "\n".join(lines)
    assert rc == 0, text
    assert "project restored: yes" in text and "NO:" not in text
    assert "SKIP 8" in text and "SKIP 10" in text
    assert [t["name"] for t in m.get_state()["tracks"]] == ["Kick", "Snare", "Bass", "Keys", "Reverb"]
    assert not list((tmp_path / "Renders").glob("*.wav")) if (tmp_path / "Renders").exists() else True       # the rendered file was removed
    assert not m.s["markers"] and not m.s["loop"] and m.s["cursor"] == 0.0


def test_a_failing_step_is_reported_and_exits_non_zero(tmp_path):
    m, box = rig(tmp_path)
    m._op_set_track_state = lambda a: m._ok(changed=0)                      # the tool says ok, REAPER did nothing
    cat = smoke.all_steps(NS)
    lines = []
    rc = smoke_auto.run_auto(box, [cat[2]], cat, NS, out=lines.append)
    assert rc == 1 and any(l.startswith("FAIL 2 mute keys") for l in lines) and "muted = False" in "\n".join(lines)


def test_an_undo_that_does_not_restore_is_a_fail(tmp_path):
    m, box = rig(tmp_path)
    orig = m._op_set_track_state

    def sticky(a):                                                          # a change the undo snapshot cannot take back
        r = orig(a)
        m.undo_stack[-1] = {"s": m.undo_stack[-1]["s"], "others": m.undo_stack[-1]["others"]}
        return r
    cat = smoke.all_steps(NS)
    m.call = (lambda orig_call: lambda op, args, label=None: orig_call(op, args, label))(m.call)
    lines = []
    # break the undo itself: edit_action undo does nothing
    real = m._op_edit_action
    m._op_edit_action = lambda a: m._ok() if a["action"] == "undo" else real(a)
    rc = smoke_auto.run_auto(box, [cat[2]], cat, NS, out=lines.append)
    assert rc == 1 and any("undo check" in l or "NO:" in l for l in lines)


def test_batch2b_verifiers_exist_for_every_step():
    cat = smoke.all_steps(NS)
    for n in cat:
        if n >= 41 or n in smoke_auto.VERIFY:
            assert n in smoke_auto.VERIFY or n in smoke_auto.VERIFY3 or n in smoke_auto.SKIP, n


def test_batch3_auto_passes_and_undoes_on_the_mock(tmp_path):
    import numpy as np
    import soundfile as sf
    import synth as S
    from test_batch2_audio import doubles_audio
    tmp = tmp_path
    m, box = rig(tmp)
    for n in ("Drums MIDI", "Snare Top", "Snare Bottom", "Lead Vox", "BV 1", "Gtr Room"):
        m.s["tracks"].append(_track(n))
    m.add_midi_item("Drums MIDI", [(k * 480 + 13, k * 480 + 100, [36, 42, 38, 42][k % 4], 60 + k) for k in range(32)] + [(20000, 20050, 38, 10)])
    sr = 44100
    rng = np.random.default_rng(1)
    true = [0.5 + k * 0.25 + rng.uniform(-0.015, 0.015) for k in range(32)]
    x = S.drum_hits(true, sr, true[-1] + 1, seed=3, noise_db=-60)
    for name, sig in (("Snare Top", x), ("Snare Bottom", -x)):
        p = tmp / f"{name}.wav"; sf.write(p, sig, sr, subtype="FLOAT")
        m.add_item(name, str(p), length=len(x) / sr, samplerate=sr)
    lead, dbl, lags, total = doubles_audio()
    for name, sig in (("Lead Vox", lead), ("BV 1", dbl)):
        p = tmp / f"{name}.wav"; sf.write(p, sig, 16000, subtype="FLOAT")
        m.add_item(name, str(p), length=total, samplerate=16000)
    a = S.pink(sr * 4, 1) * 0.1
    p = tmp / "room.wav"; sf.write(p, np.stack([a, a], 1).astype(np.float32), sr, subtype="FLOAT")
    m.add_item("Gtr Room", str(p), length=4.0, channels=2, samplerate=sr)

    cat = smoke.all_steps(NS)
    lines = []
    rc = smoke_auto.run_auto(box, [cat[n] for n in range(71, 79)], cat, NS, out=lines.append)
    assert rc == 0 and lines[-1].strip().startswith("8 PASS, 0 FAIL"), "\n".join(lines)
    assert "NO:" not in "\n".join(lines)


def test_batch3_auto_on_an_empty_project_makes_its_own_midi_and_skips_audio(tmp_path):
    from reaper_voice.reaper_bridge.mock import _track
    m, box = rig(tmp_path)
    m.s["tracks"].insert(0, _track("Drums"))
    ns = argparse.Namespace(**{**vars(NS), "midi": "Drums"})
    cat = smoke.all_steps(ns)
    lines = []
    rc = smoke_auto.run_auto(box, [cat[n] for n in range(71, 79)], cat, ns, out=lines.append)
    text = "\n".join(lines)
    assert rc == 0 and "4 PASS, 0 FAIL, 4 SKIP" in text and "no track called Snare Top" in text, text
    assert not m._real_items()                                        # the test clip was undone each time


def _nosave_rig(tmp_path, name="My Song"):
    m, box = rig(tmp_path, name)
    f = tmp_path / f"{name}.RPP"
    f.write_text("<REAPER_PROJECT>")
    m.s["project"]["path"] = str(f)
    return m, box, f


def _ns(**kw):
    return argparse.Namespace(**{**vars(NS), "allow_project": "My Song", "no_save": True, **kw})


def test_no_save_runs_on_the_named_project_and_leaves_the_file_alone(tmp_path):
    m, box, f = _nosave_rig(tmp_path)
    a = _ns()
    cat = smoke.all_steps(a)
    items = [cat[n] for n in sorted(cat) if (n < 60 and n not in (*range(37, 41), 56)) or n in (67, 68)]
    lines = []
    rc = smoke_auto.run_auto(box, items, cat, a, out=lines.append)
    text = "\n".join(lines)
    assert rc == 0, text
    assert "SKIP 54" in text and "SKIP 67" in text and "SKIP 68" in text
    assert "PASS no-save check" in text and text.rstrip().endswith("Close this project WITHOUT saving.")
    assert not [w for w in m.writes if w[0] in smoke_auto.NOSAVE_BLOCKED_OPS]


def test_no_save_refuses_unsaved_changes_other_names_and_missing_allow(tmp_path, capsys):
    m, box, f = _nosave_rig(tmp_path)
    cat = smoke.all_steps(_ns())
    m.s["project"]["dirty"] = True
    assert smoke_auto.run_auto(box, [cat[2]], cat, _ns()) == 2 and "unsaved changes" in capsys.readouterr().err
    m.s["project"]["dirty"] = False
    assert smoke_auto.run_auto(box, [cat[2]], cat, _ns(allow_project="my song")) == 2          # exact name only
    assert smoke_auto.run_auto(box, [cat[2]], cat, _ns(allow_project=None)) == 2 and not m.writes
    assert smoke.main(["--auto", "--no-save"]) == 2 and "--allow-project" in capsys.readouterr().err


def test_no_save_guard_blocks_save_ops_and_a_changed_file_fails(tmp_path):
    assert smoke_auto.nosave_blocked("save_as", {}) and smoke_auto.nosave_blocked("edit_action", {"action": "save"})
    assert smoke_auto.nosave_blocked("edit_action", {"action": "undo"}) is None
    m, box, f = _nosave_rig(tmp_path)
    a = _ns()
    cat = smoke.all_steps(a)
    lines = []
    c0 = cat[2]
    orig = box.run

    def sneaky(tool, args, *r, **k):
        f.write_text("<REAPER_PROJECT>changed")
        return orig(tool, args, *r, **k)
    box.run = sneaky
    assert smoke_auto.run_auto(box, [c0], cat, a, out=lines.append) == 1
    assert "FAIL no-save check" in "\n".join(lines)


def test_repeat_that_was_on_before_is_put_back_after_clear_loop(tmp_path):
    m, box = rig(tmp_path)
    m.s["loop"] = True                                   # REAPER's repeat flag is not in undo; the real session had it on
    cat = smoke.all_steps(NS)
    lines = []
    assert smoke_auto.run_auto(box, [cat[24], cat[25]], cat, NS, out=lines.append) == 0, "\n".join(lines)
    assert m.s["loop"] is True and "NO:" not in "\n".join(lines)
