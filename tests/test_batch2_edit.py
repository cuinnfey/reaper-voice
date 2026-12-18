"""Batch 2 part 3: MIDI velocity and timing, audio drum quantize, align_doubles stretch, make_mono fake-stereo detection."""
import numpy as np
import pytest
import soundfile as sf

import synth as S
from reaper_voice.analysis import onsets, stereo
from reaper_voice.midi import gm, grid as gr, velocity as vel

PPQ = 960          # mock: 120 bpm, 4/4, so one QN = 0.5 s = 960 ppq


def trk(mock, name):
    return next(t for t in mock.s["tracks"] if t["name"] == name)


def yes(box):
    return box.run("confirm_pending", {"answer": "yes"})


def undo(box):
    assert box.run("edit_action", {"action": "undo"})["ok"]


def notes(it):
    return [(n["s"], n["e"], n["p"], n["v"], n["mu"]) for n in it["notes"]]


def wav(tmp_path, name, x, sr):
    p = tmp_path / name
    sf.write(p, x, sr, subtype="FLOAT")
    return str(p)


# ---------------------------------------------------------------- pure maths
def test_grid_parser():
    assert gr.parse_grid("1/16") == 0.25 and gr.parse_grid("1/8") == 0.5 and gr.parse_grid("sixteenths") == 0.25
    assert gr.parse_grid("1/16t") == pytest.approx(1 / 6) and gr.parse_grid("eighth triplets") == pytest.approx(1 / 3)
    assert gr.parse_grid("1/16q") == pytest.approx(0.2) and gr.parse_grid("1/16 quintuplet") == pytest.approx(0.2)
    assert gr.parse_grid("1/16s") == pytest.approx(4 / 28) and gr.parse_grid("16") == 0.25
    assert gr.grid_label("1/16q") == "1/16 quintuplet"
    with pytest.raises(ValueError):
        gr.parse_grid("1/12")
    with pytest.raises(ValueError):
        gr.parse_grid("banana")


def test_quantize_strength_swing_and_ms():
    assert gr.quantize(1.1, 0.0, 0.25, 100) == pytest.approx(1.0)
    assert gr.quantize(1.1, 0.0, 0.25, 50) == pytest.approx(1.05)                  # half the distance
    assert gr.target_qn(0.5, 0.0, 0.5, 66) == pytest.approx(0.5 + 0.16)             # second 1/8 of a pair moves to ~2/3
    assert gr.target_qn(0.0, 0.0, 0.5, 66) == pytest.approx(0.0)
    assert gr.target_qn(4.6, 4.0, 0.5, 50) == pytest.approx(4.5)                    # from the bar start
    assert gr.ms_to_ppq(1, 120, 960) == pytest.approx(1.92)


def test_velocity_maths_and_seed():
    v = np.array([10, 64, 100, 127, 1])
    h1, h2 = vel.humanize(v, 8, 7), vel.humanize(v, 8, 7)
    assert (h1 == h2).all() and (np.abs(h1 - v) <= 8).all() and h1.min() >= 1 and h1.max() <= 127
    r = vel.randomize(1000, 70, 100, 3)
    assert r.min() >= 70 and r.max() <= 100
    assert vel.curve(np.array([64]), "compress")[0] == 64 and vel.curve(np.array([127]), "compress")[0] == 102
    assert vel.curve(np.array([32]), "harder")[0] > 32 and vel.curve(np.array([32]), "softer")[0] < 32
    off = vel.feel_offsets_ms(["kick", "snare", "hats", "other"], "tight", 1)
    assert (off == 0).all()
    off = vel.feel_offsets_ms(["kick"] * 500 + ["snare"] * 500, "dilla", 1)
    assert np.mean(off[:500]) == pytest.approx(-8, abs=1) and np.mean(off[500:]) == pytest.approx(16, abs=1)


def test_gm_map_and_note_names():
    m = gm.drum_map({"kick": [24]})
    assert gm.role_of(24, m) == "kick" and gm.role_of(36, m) == "other" and gm.role_of(42, m) == "hats"
    assert gm.parse_note("c2") == 36 and gm.parse_note("c4") == 60 and gm.parse_note("f#2") == 42 and gm.parse_note("38") == 38
    want, bad = gm.pitches_for(["hi hats", "snare", "zz"], gm.GM)
    assert want == {42, 44, 46, 37, 38, 39, 40} and bad == ["zz"]


# ---------------------------------------------------------------- MIDI tools on the mock
@pytest.fixture
def drums(mock):
    t = trk(mock, "Kick In")
    t["name"] = "Drums MIDI"
    rng = np.random.default_rng(2)
    ns = []
    for k in range(32):                                     # 8 bars of 1/8 notes, hats every 1/8, kick/snare on beats
        s = k * 480 + rng.integers(-60, 60)
        ns.append((max(0, s), max(0, s) + 100, 42, int(rng.integers(40, 110))))
        if k % 4 == 0:
            ns.append((k * 480 + 7, k * 480 + 107, 36, 100))
        if k % 4 == 2:
            ns.append((k * 480 - 9, k * 480 + 91, 38, 90))
    ns += [(10000, 10050, 38, 12), (12000, 12050, 38, 20)]  # ghost notes
    it = mock.add_midi_item("Drums MIDI", sorted(ns), pos=0.0, length=16.0)
    return mock, it


def test_quantize_moves_all_notes_to_the_grid_and_undo(box, drums):
    mock, it = drums
    before = notes(it)
    r = box.run("edit_midi_timing", {"track": "Drums MIDI", "grid": "1/16", "strength_percent": 100})
    assert r["needs"] == "confirm" and "to 1/16 at 100%" in r["summary"] and "CC data is not moved" in r["summary"]
    assert notes(it) == before and not mock.writes
    yes(box)
    assert [w[0] for w in mock.writes] == ["write_notes"]
    for s, e, p, v, mu in notes(it):
        assert s % 240 == pytest.approx(0, abs=0.01) or s % 240 == pytest.approx(240, abs=0.01)
    lengths = sorted(e - s for s, e, *_ in notes(it))
    assert lengths == sorted(e - s for s, e, *_ in before)                              # lengths kept
    undo(box)
    assert notes(mock._item(it["guid"])) == before


def test_quantize_strength_and_pitch_filter(box, drums):
    mock, it = drums
    hats_before = {(s, v): s for s, e, p, v, mu in notes(it) if p == 42}
    box.run("edit_midi_timing", {"track": "Drums MIDI", "grid": "1/8", "strength_percent": 50, "pitches": "kick"})
    yes(box)
    after = notes(mock._item(it["guid"]))
    kicks = [s for s, e, p, v, mu in after if p == 36]
    assert all(abs((s % 480) - 3.5) < 0.6 or abs(s % 480 - 480) < 4 for s in kicks)       # 7 ppq off -> 3.5
    assert {(s, v): s for s, e, p, v, mu in after if p == 42} == hats_before             # hats untouched


def test_dilla_feel_pushes_kick_early_and_snare_late(box, drums):
    mock, it = drums
    r = box.run("edit_midi_timing", {"track": "Drums MIDI", "action": "feel", "feel": "dilla", "seed": 5})
    assert "dilla feel" in r["summary"] and "kick -8 ms" in r["summary"] and r["seed"] == 5
    yes(box)
    after = notes(mock._item(it["guid"]))
    def offs(p):
        out = []
        for s, *_x in [n for n in after if n[2] == p]:
            g = round(s / 240) * 240
            out.append((s - g) / 1.92)                                                  # ppq -> ms at 120 bpm
        return np.array(out)
    assert np.median(offs(36)) < -2 and np.median(offs(38)) > 6
    r2 = box.run("edit_midi_timing", {"track": "Drums MIDI", "action": "feel"})
    assert r2["needs"] == "choose"


def test_drunk_feel_uses_the_quintuplet_grid(box, drums):
    r = box.run("edit_midi_timing", {"track": "Drums MIDI", "action": "feel", "feel": "drunk", "seed": 1})
    assert "1/16 quintuplet at 40%" in r["summary"]


def test_velocity_humanize_randomize_curve(box, drums):
    mock, it = drums
    before = notes(it)
    r = box.run("edit_midi_velocity", {"track": "Drums MIDI", "action": "humanize", "pitches": "hats", "seed": 3})
    assert r["needs"] == "confirm" and "Humanize by up to 8" in r["summary"] and r["preview"]
    yes(box)
    after = notes(mock._item(it["guid"]))
    for b, a in zip(before, after):
        assert a[0] == b[0] and (abs(a[3] - b[3]) <= 8 if b[2] == 42 else a[3] == b[3])
    box.run("edit_midi_velocity", {"track": "Drums MIDI", "action": "randomize", "low": 70, "high": 100, "pitches": "hats"})
    yes(box)
    assert all(70 <= n[3] <= 100 for n in notes(mock._item(it["guid"])) if n[2] == 42)
    assert box.run("edit_midi_velocity", {"track": "Drums MIDI", "action": "randomize"})["needs"] == "retry"
    assert box.run("edit_midi_velocity", {"track": "Drums MIDI", "action": "curve"})["needs"] == "choose"
    box.run("edit_midi_velocity", {"track": "Drums MIDI", "action": "curve", "curve": "compress"})
    yes(box)
    assert all(1 <= n[3] <= 127 for n in notes(mock._item(it["guid"])))


def test_remove_and_mute_ghost_notes(box, drums):
    mock, it = drums
    n0 = len(it["notes"])
    r = box.run("edit_midi_velocity", {"track": "Drums MIDI", "action": "remove_ghosts", "low": 25})
    assert "Delete 2 notes under velocity 25" in r["summary"] and "mute them instead" in r["summary"]
    yes(box)
    assert len(mock._item(it["guid"])["notes"]) == n0 - 2
    undo(box)
    box.run("edit_midi_velocity", {"track": "Drums MIDI", "action": "remove_ghosts", "low": 25, "mute_instead": True})
    yes(box)
    it2 = mock._item(it["guid"])
    assert len(it2["notes"]) == n0 and sum(n["mu"] for n in it2["notes"]) == 2


def test_midi_plan_refused_when_notes_changed(box, drums):
    mock, it = drums
    box.run("edit_midi_velocity", {"track": "Drums MIDI", "action": "humanize"})
    it["notes"][0]["v"] = 1                                                             # edited by hand before the yes
    r = yes(box)
    assert not r["ok"] and "changed" in r["summary"]


def test_midi_tools_need_midi_and_known_drums(box, drums):
    assert box.run("edit_midi_timing", {"track": "Keys"})["needs"] == "retry"
    assert box.run("edit_midi_velocity", {"track": "Drums MIDI", "action": "humanize", "pitches": "kazoo"})["needs"] == "retry"
    assert box.run("edit_midi_timing", {"track": "Drums MIDI", "grid": "1/12"})["needs"] == "retry"


def test_selected_items_scope(box, drums):
    mock, it = drums
    other = mock.add_midi_item("Drums MIDI", [(10, 110, 36, 90)], pos=20.0, length=4.0)
    other["selected"] = True
    r = box.run("edit_midi_timing", {"track": "Drums MIDI"})
    assert "the selected clips" in r["summary"] and "1 note" in r["summary"]


# ---------------------------------------------------------------- audio drum quantize
def drum_take(sr=44100, jitter=0.015, bars=8, seed=1):
    rng = np.random.default_rng(seed)
    step = 0.125                                                                        # 1/16 at 120 bpm
    grid_t = [0.5 + k * step * 2 for k in range(bars * 8)]
    true = [g + rng.uniform(-jitter, jitter) for g in grid_t]
    return S.drum_hits(true, sr, true[-1] + 1.0, seed=3, noise_db=-60), true, grid_t


def test_onset_detection_accuracy():
    sr = 44100
    x, true, _ = drum_take(sr)
    h = onsets.detect(x, sr, onsets.BANDS["snare"])
    assert len(h) == len(true)
    err = sorted(min(abs(a - b) for a in h) for b in true)
    assert err[int(0.95 * len(err))] < 0.001 and err[-1] < 0.005


@pytest.fixture
def kit(mock, tmp_path):
    sr = 44100
    x, true, grid_t = drum_take(sr)
    f = wav(tmp_path, "sn.wav", x, sr)
    total = len(x) / sr
    mock.add_item("Snare Top", f, pos=0.0, length=total, samplerate=sr)
    mock.add_item("Snare Bottom", wav(tmp_path, "sb.wav", -x, sr), pos=0.0, length=total, samplerate=sr)
    return mock, true, grid_t, total


def test_quantize_audio_detect_marks_hits(box, kit):
    mock, true, grid_t, total = kit
    r = box.run("quantize_audio", {"track": "Snare Top", "grid": "1/16"})
    assert r["ok"] and r["hits"] == len(true) and "blue markers" in r["summary"]
    ms = [m for m in mock.s["markers"] if m["name"].startswith("vb:hit")]
    assert len(ms) == len(true) and not ms[0]["region"]
    assert [w[0] for w in mock.writes] == ["review_markers"]


def items_on(mock, name):
    g = trk(mock, name)["guid"]
    return sorted((i for i in mock._real_items() if i["track"] == g), key=lambda i: i["pos"])


def test_quantize_audio_apply_split_moves_hits_onto_the_grid(box, kit):
    mock, true, grid_t, total = kit
    box.run("quantize_audio", {"track": "Snare Top"})
    r = box.run("quantize_audio", {"track": "Snare Top", "action": "apply", "strength_percent": 100, "with_tracks": "Snare Bottom"})
    assert r["needs"] == "confirm" and "Snare Top, Snare Bottom" in r["summary"] and "same cuts" in r["summary"]
    yes(box)
    assert [w[0] for w in mock.writes] == ["review_markers", "apply_edits"]
    top, bot = items_on(mock, "Snare Top"), items_on(mock, "Snare Bottom")
    assert len(top) == len(bot) > 40 and [round(i["pos"], 6) for i in top] == [round(i["pos"], 6) for i in bot]   # same cuts
    # each slice's hit (8 ms after its source cut) now sits on a grid line
    off = []
    for i in top[1:]:
        hit_src = i["startoffs"] + 0.008 if i["fadein"] else None
        if hit_src is None:
            continue
        hit_now = i["pos"] + (hit_src - i["startoffs"])
        off.append(abs(hit_now - round(hit_now / 0.125) * 0.125))
    assert off and np.percentile(off, 95) < 0.0015, max(off)
    # no gaps: each slice ends where the next starts
    for a, b in zip(top, top[1:]):
        assert a["pos"] + a["len"] == pytest.approx(b["pos"], abs=1e-6)
    assert not [m for m in mock.s["markers"] if m["name"].startswith("vb:hit")]
    undo(box)
    assert len(items_on(mock, "Snare Top")) == 1


def test_quantize_audio_apply_strength_and_doubtful(box, kit):
    mock, true, grid_t, total = kit
    plan = onsets.plan_shifts([0.5 + 0.06, 1.0 + 0.004, 1.5 + 0.002], lambda t: (round(t / 0.125) * 0.125, 0.125), 0.5)
    assert plan[0]["doubtful"] and not plan[0]["moved"]                                  # 60 ms off a 125 ms grid
    assert plan[1]["shift"] == pytest.approx(-0.002) and not plan[2]["moved"]           # within 3 ms: left
    assert box.run("quantize_audio", {"track": "Snare Top", "action": "apply"})["needs"] == "retry"   # no markers yet


def test_quantize_audio_stretch_markers(box, kit):
    mock, true, grid_t, total = kit
    box.run("quantize_audio", {"track": "Snare Top"})
    r = box.run("quantize_audio", {"track": "Snare Top", "action": "apply", "method": "stretch", "strength_percent": 100})
    assert "Stretch markers" in r["summary"]
    yes(box)
    it = items_on(mock, "Snare Top")[0]
    mk = it["stretch_list"]
    assert len(mk) % 3 == 0 and len(mk) >= 30 and len(items_on(mock, "Snare Top")) == 1
    anchors = mk[1::3]
    assert all(abs(p - round(p / 0.125) * 0.125) < 0.0015 for p, src in anchors)        # anchor lands on the grid
    assert all(p == pytest.approx(src) for p, src in mk[0::3])                          # guards stay


# ---------------------------------------------------------------- align_doubles stretch=True
def test_align_doubles_stretch_markers(box, mock, tmp_path):
    from test_batch2_audio import doubles_audio
    sr = 16000
    lead, dbl, lags, total = doubles_audio()
    mock.add_item("Lead Vox", wav(tmp_path, "l.wav", lead, sr), pos=0.0, length=total, samplerate=sr)
    mock.add_item("BV 1", wav(tmp_path, "d.wav", dbl, sr), pos=0.0, length=total, samplerate=sr)
    r = box.run("align_doubles", {"lead": "Lead Vox", "doubles": "BV 1", "stretch": True})
    assert r["needs"] == "confirm" and "stretch markers" in r["summary"]
    yes(box)
    its = items_on(mock, "BV 1")
    assert len(its) == 1                                                                 # no cuts in stretch mode
    mk = its[0]["stretch_list"]
    assert mk[0] == [0.0, 0.0] and mk[-1][0] == pytest.approx(total) and len(mk) > 10
    for (p1, s1), (p2, s2) in zip(mk, mk[1:]):
        assert 0.85 - 1e-6 <= (p2 - p1) / (s2 - s1) <= 1.15 + 1e-6
    # an anchor inside phrase k is moved by about minus that phrase's lag
    starts = [1 + k * 3.8 for k in range(10)]
    for p, s in mk[1:-1]:
        k = max(i for i, st in enumerate(starts) if st <= s + 0.3)
        assert (p - s) * 1000 == pytest.approx(-lags[k], abs=4)


# ---------------------------------------------------------------- make_mono with measurement
def stereo_file(tmp_path, name, kind, sr=44100, dur=4.0):
    rng = np.random.default_rng(1)
    n = int(sr * dur)
    a = S.pink(n, 1) * 0.1
    if kind == "dual":
        x = np.stack([a, a], 1)
    elif kind == "left":
        x = np.stack([a, a * 1e-4], 1)
    else:
        x = np.stack([a, S.pink(n, 2) * 0.1], 1)
    p = tmp_path / name
    sf.write(p, x.astype(np.float32), sr, subtype="FLOAT")
    return str(p)


def test_stereo_classify_and_gain():
    n = 44100 * 2
    a = S.pink(n, 1) * 0.1
    assert stereo.classify(np.stack([a, a], 1))["kind"] == "dual_mono"
    assert stereo.classify(np.stack([a, a + S.pink(n, 3) * 0.01], 1))["kind"] == "near_mono"
    assert stereo.classify(np.stack([a, S.pink(n, 2) * 0.1], 1))["kind"] == "true_stereo"
    c = stereo.classify(np.stack([a * 1e-4, a], 1))
    assert c["kind"] == "one_sided" and c["live"] == "right"
    assert stereo.match_gain_db(np.stack([a, a], 1), "sum", 0.0, 0.707) == pytest.approx(3.0, abs=0.1)
    # independent noise: the sum has half the energy of L + R, so width 0 needs about +6 at a -3 dB law (clamped at 6)
    assert stereo.match_gain_db(np.stack([a, S.pink(n, 2) * 0.1], 1), "sum", 0.0, 0.707) == pytest.approx(6.0, abs=0.2)


def test_make_mono_auto_uses_what_the_audio_is(box, mock, tmp_path):
    mock.add_item("Gtr L", stereo_file(tmp_path, "d.wav", "dual"), length=4.0, channels=2)
    mock.add_item("Gtr R", stereo_file(tmp_path, "l.wav", "left"), length=4.0, channels=2)
    mock.add_item("Keys", stereo_file(tmp_path, "s.wav", "true"), length=4.0, channels=2)
    mock.add_item("Bass DI", stereo_file(tmp_path, "m.wav", "dual"), length=4.0, channels=1)
    r = box.run("make_mono", {"tracks": ["Gtr L", "Gtr R", "Keys", "Bass DI"]})
    assert r["needs"] == "confirm" and "Gtr L measured dual mono" in r["summary"] and "Keys measured true stereo" in r["summary"]
    assert "Bass DI already plays mono clips" in r["summary"]
    yes(box)
    assert trk(mock, "Gtr L")["chanmode"] == 2 and trk(mock, "Gtr L")["width"] == 1.0
    assert trk(mock, "Gtr R")["chanmode"] == 3                                          # only the live left channel
    assert trk(mock, "Keys")["width"] == 0.0 and trk(mock, "Keys")["chanmode"] == 0
    assert trk(mock, "Gtr L")["vol_db"] == pytest.approx(3.0, abs=0.15)
    assert trk(mock, "Keys")["vol_db"] == pytest.approx(6.0, abs=0.25)


# ---------------------------------------------------------------- smoke set
def test_smoke_batch3_steps_run_on_the_mock(box, mock):
    from reaper_voice.reaper_bridge import smoke
    items = smoke.batch3_steps("Drums MIDI", "Snare Top", "Snare Bottom", "Lead Vox", "BV 1", "Gtr Room")
    res = smoke.run(box, items, ask=lambda prompt: "", out=lambda *_: None, sleep=lambda s: None)
    assert [t.split()[0] for t, _ in res] == [str(n) for n in range(71, 71 + len(items))]
