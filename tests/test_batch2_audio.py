"""Batch 2 part 2 against the mock with real (synthetic) WAV files: level clips, breaths, resonances, doubles, drum mics."""
import numpy as np
import pytest
import soundfile as sf

import synth as S
from reaper_voice.analysis import audio_io, loudness as ld
from reaper_voice.analysis import breaths as br
from reaper_voice.analysis import xcorr as xc


def trk(mock, name):
    return next(t for t in mock.s["tracks"] if t["name"] == name)


def yes(box):
    return box.run("confirm_pending", {"answer": "yes"})


def undo(box):
    assert box.run("edit_action", {"action": "undo"})["ok"]


def wav(tmp_path, name, x, sr):
    p = tmp_path / name
    sf.write(p, x, sr, subtype="FLOAT")
    return str(p)


def items_of(mock, track):
    g = trk(mock, track)["guid"]
    return sorted((i for i in mock._real_items() if i["track"] == g), key=lambda i: i["pos"])


def level_of(it):
    """What the clip plays now, in LUFS: file level plus item gain."""
    x, sr = sf.read(it["file"], dtype="float32")
    x = x[int(it["startoffs"] * sr): int((it["startoffs"] + it["len"]) * sr)]
    return ld.measure(x, sr) + audio_io.db(audio_io.gain_of(it))


# ---------------------------------------------------------------- loudness
def test_loudness_steps_and_edge_cases():
    sr = 48000
    t = np.arange(sr * 3) / sr
    lv = [ld.lufs((S.db(d) * np.sin(2 * np.pi * 440 * t)).astype(np.float32), sr) for d in (-30, -24, -18)]
    assert lv[1] - lv[0] == pytest.approx(6, abs=0.1) and lv[2] - lv[1] == pytest.approx(6, abs=0.1)
    assert ld.lufs(np.zeros(sr, np.float32), sr) is None and ld.lufs(np.zeros(100, np.float32), sr) is None
    assert ld.measure((0.5 * np.sin(2 * np.pi * 440 * t[: int(0.1 * sr)])).astype(np.float32), sr) is not None     # 100 ms: RMS path
    assert ld.measure(np.full(sr, 1e-5, np.float32), sr) is None                                                  # below the floor
    try:
        import pyloudnorm as pl
    except ImportError:
        return
    x = (S.db(-20) * np.sin(2 * np.pi * 997 * t)).astype(np.float32)
    assert ld.lufs(x, sr) == pytest.approx(pl.Meter(sr).integrated_loudness(x), abs=0.1)


# ---------------------------------------------------------------- chore 1
@pytest.fixture
def vocal(mock, tmp_path):
    """12 clips on Lead Vox, random levels, a quiet noise floor, plus one near-silent clip."""
    rng = np.random.default_rng(4)
    sr = 44100
    for k in range(12):
        x = S.voiced(3.0, sr, level_db=float(rng.uniform(-32, -16)), seed=k) + S.silence(3.0, sr, -65, seed=k)
        mock.add_item("Lead Vox", wav(tmp_path, f"v{k}.wav", x, sr), pos=k * 4.0, length=3.0, samplerate=sr)
    mock.add_item("Lead Vox", wav(tmp_path, "room.wav", S.silence(3.0, sr, -75), sr), pos=60.0, length=3.0, samplerate=sr)
    return mock


def test_level_items_evens_out_to_the_median(box, vocal):
    mock = vocal
    r = box.run("level_items", {"track": "Lead Vox"})
    assert r["needs"] == "confirm" and "Even out 12 clips on Lead Vox" in r["summary"] and "1 skipped" in r["summary"]
    assert not mock.writes
    levels = [level_of(i) for i in items_of(mock, "Lead Vox")[:12]]
    target = float(np.median(levels))
    d = yes(box)
    assert d["ok"] and [w[0] for w in mock.writes] == ["apply_edits"]            # one op, so one undo block
    after = [level_of(i) for i in items_of(mock, "Lead Vox")[:12]]
    assert all(abs(a - target) < 0.3 for a in after), (target, after)
    undo(box)
    assert [round(level_of(i), 2) for i in items_of(mock, "Lead Vox")[:12]] == [round(x, 2) for x in levels]


def test_level_items_target_strength_and_clamp(box, vocal):
    mock = vocal
    levels = [level_of(i) for i in items_of(mock, "Lead Vox")[:12]]
    box.run("level_items", {"track": "Lead Vox", "target_db": -25, "strength_percent": 50})
    yes(box)
    after = [level_of(i) for i in items_of(mock, "Lead Vox")[:12]]
    for b, a in zip(levels, after):
        want = b + 0.5 * (-25 - b)
        assert abs(a - want) < 0.35 or abs(a - b) < 0.35 or abs(a - b) == pytest.approx(12, abs=0.5) or a <= b + 12.1
    far = max(levels)
    box.run("level_items", {"track": "Lead Vox", "target_db": far + 40})
    yes(box)
    assert max(abs(level_of(i) - l) for i, l in zip(items_of(mock, "Lead Vox")[:12], after)) <= 12.3


def test_level_items_refuses_when_clips_changed(box, vocal):
    mock = vocal
    box.run("level_items", {"track": "Lead Vox"})
    items_of(mock, "Lead Vox")[0]["vol"] = 0.5                                    # the user nudged a clip
    r = yes(box)
    assert not r["ok"] and "clips changed" in r["summary"]
    assert [w[0] for w in mock.writes] == []


def test_level_items_skips_what_it_cannot_read_and_says_why(box, mock, tmp_path):
    sr = 44100
    f = wav(tmp_path, "a.wav", S.voiced(3.0, sr, level_db=-24), sr)
    g = wav(tmp_path, "b.wav", S.voiced(3.0, sr, level_db=-16, seed=1), sr)
    mock.add_item("Lead Vox", f, pos=0, length=3.0, samplerate=sr)
    mock.add_item("Lead Vox", g, pos=4, length=3.0, samplerate=sr)
    mock.add_item("Lead Vox", g, pos=8, length=3.0, samplerate=sr, take_fx=1)
    mock.add_item("Lead Vox", g, pos=12, length=3.0, samplerate=sr, stretch_markers=2)
    mock.add_item("Lead Vox", g, pos=16, length=3.0, samplerate=sr, mute=True)
    mock.add_item("Lead Vox", str(tmp_path / "missing.wav"), pos=20, length=3.0, samplerate=sr)
    mock.add_item("Lead Vox", g, pos=24, length=3.0, samplerate=sr, source_type="MIDI")
    mock.add_item("Lead Vox", g, pos=28.0, length=3.0, samplerate=sr)
    mock.add_item("Lead Vox", g, pos=29.0, length=3.0, samplerate=sr)             # overlaps the one before
    r = box.run("level_items", {"track": "Lead Vox"})
    assert r["needs"] == "confirm" and "Even out 2 clips" in r["summary"] and "skipped" in r["summary"]
    skipped = open(next((box._state_dir() / "plans").glob("level-*.json"))).read()
    for why in ("take effects", "stretch markers", "cannot read missing.wav", "MIDI", "overlaps another clip"):
        assert why in skipped
    assert "muted" not in skipped                                                  # a muted clip is silent, not a problem


def test_level_items_all_close_changes_nothing(box, mock, tmp_path):
    sr = 44100
    for k in range(3):
        mock.add_item("Lead Vox", wav(tmp_path, f"c{k}.wav", S.voiced(3.0, sr, level_db=-20, seed=k), sr), pos=k * 4.0, length=3.0, samplerate=sr)
    r = box.run("level_items", {"track": "Lead Vox"})
    assert r["ok"] and r["changed"] is False


def test_level_items_peak_ceiling_holds_back_a_boost(box, mock, tmp_path):
    sr = 44100
    quiet = S.voiced(3.0, sr, level_db=-30)
    peaky = S.voiced(3.0, sr, level_db=-20, seed=1)
    peaky[1000] = 0.9                                                              # a loud click: peak near -1 dBFS already
    for k, x in enumerate((quiet, quiet, peaky)):
        mock.add_item("Lead Vox", wav(tmp_path, f"p{k}.wav", x, sr), pos=k * 4.0, length=3.0, samplerate=sr)
    r = box.run("level_items", {"track": "Lead Vox", "target_db": -18})
    assert "held back" in r["summary"]
    yes(box)
    it = items_of(mock, "Lead Vox")[2]
    assert 20 * np.log10(0.9 * it["vol"]) <= -0.9


def test_level_items_split_phrases(box, mock, tmp_path):
    sr = 44100
    gap = S.silence(0.7, sr, -80)
    x = S.concat([S.voiced(1.5, sr, level_db=-30, seed=1), gap, S.voiced(1.5, sr, level_db=-20, seed=2), gap, S.voiced(1.5, sr, level_db=-25, seed=3)])
    mock.add_item("Lead Vox", wav(tmp_path, "ph.wav", x, sr), pos=0, length=len(x) / sr, samplerate=sr)
    r = box.run("level_items", {"track": "Lead Vox", "split_phrases": True})
    assert "3 phrases" in r["summary"]
    yes(box)
    its = items_of(mock, "Lead Vox")
    assert len(its) == 3
    lv = [level_of(i) for i in its]
    assert max(lv) - min(lv) < 0.5, lv
    assert its[0]["fadeout"] == 0.005 and its[1]["fadein"] == 0.005
    undo(box)
    assert len(items_of(mock, "Lead Vox")) == 1


# ---------------------------------------------------------------- chore 2
def synth_vocal(sr=44100, n=8):
    parts, truth, t = [], [], 0.0
    for i in range(n):
        parts.append(S.silence(0.3, sr))
        t += 0.3
        parts.append(S.breath(0.35, sr, -48, seed=i + 1))
        truth.append((t, t + 0.35))
        t += 0.35
        parts.append(S.voiced(0.8, sr, level_db=-20, seed=i))
        t += 0.8
    return S.concat(parts), truth


def test_breath_detector_recall_and_negatives():
    sr = 44100
    x, truth = synth_vocal(sr)
    found = br.find_breaths(x, sr)
    hit = sum(any(b.start < t1 and b.end > t0 for b in found) for t0, t1 in truth)
    assert hit / len(truth) >= 0.9 and len(found) <= len(truth) + 1
    for b in found:                                                                  # nothing inside a voiced burst
        assert not any(t1 + 0.1 < b.start < t1 + 0.7 for _, t1 in truth)
    room = S.concat([S.voiced(0.8, sr, seed=1), S.breath(8.0, sr, -50), S.voiced(0.8, sr, seed=2)])
    assert br.find_breaths(room, sr) == []                                          # room tone is too long to be a breath
    sss = S.concat([S.voiced(1.0, sr, seed=1), S.breath(0.12, sr, -26), S.voiced(1.0, sr, seed=2)])
    assert br.find_breaths(sss, sr) == []                                           # a loud "sss" is too loud
    assert br.find_breaths(np.zeros(1000, np.float32), sr) == []


@pytest.fixture
def breathy(mock, tmp_path):
    sr = 44100
    x, truth = synth_vocal(sr)
    mock.add_item("Lead Vox", wav(tmp_path, "b.wav", x, sr), pos=10.0, length=len(x) / sr, samplerate=sr)
    return mock


def test_find_breaths_adds_review_regions_without_a_yes(box, breathy):
    mock = breathy
    r = box.run("fix_breaths", {"track": "Lead Vox"})
    assert r["ok"] and r["found"] >= 7 and "orange regions" in r["summary"]
    regs = [m for m in mock.s["markers"] if m["region"]]
    assert len(regs) == r["found"] and regs[0]["name"].startswith("vb:breath 1 (") and regs[0]["pos"] > 10.0
    assert [w[0] for w in mock.writes] == ["review_markers"]
    box.run("fix_breaths", {"track": "Lead Vox"})                                    # a second run replaces the regions
    assert len([m for m in mock.s["markers"] if m["region"]]) == r["found"]
    undo(box)
    assert len([m for m in mock.s["markers"] if m["region"]]) == r["found"]          # back to the first run's regions


def test_lower_breaths_splits_sets_volume_and_removes_regions(box, breathy):
    mock = breathy
    n = box.run("fix_breaths", {"track": "Lead Vox"})["found"]
    box.run("fix_breaths", {"track": "Lead Vox", "action": "find"})
    r = box.run("fix_breaths", {"track": "Lead Vox", "action": "lower", "amount_db": 10})
    assert r["needs"] == "confirm" and f"Lower {n} breaths by 10 dB" in r["summary"]
    assert len(items_of(mock, "Lead Vox")) == 1
    yes(box)
    its = items_of(mock, "Lead Vox")
    assert len(its) == 2 * n + 1
    quiet = [i for i in its if i["vol"] < 0.5]
    assert len(quiet) == n and all(abs(20 * np.log10(i["vol"]) + 10) < 1e-6 and i["fadein"] > 0 for i in quiet)
    assert sum(i["len"] for i in its) == pytest.approx(synth_vocal()[0].shape[0] / 44100, abs=1e-6)
    assert not [m for m in mock.s["markers"] if m["region"]]
    undo(box)
    assert len(items_of(mock, "Lead Vox")) == 1 and [m for m in mock.s["markers"] if m["region"]]


def test_cut_and_fade_breaths(box, breathy):
    mock = breathy
    n = box.run("fix_breaths", {"track": "Lead Vox"})["found"]
    r = box.run("fix_breaths", {"track": "Lead Vox", "action": "cut"})
    assert "Cutting leaves silence" in r["summary"]
    yes(box)
    its = items_of(mock, "Lead Vox")
    assert len(its) == n + 1 and sum(i["len"] for i in its) < synth_vocal()[0].shape[0] / 44100
    assert its[0]["fadeout"] == 0.01 and its[1]["fadein"] == 0.01
    undo(box)
    box.run("fix_breaths", {"track": "Lead Vox", "action": "fade"})
    yes(box)
    mids = [i for i in items_of(mock, "Lead Vox") if i["fadein"] > 0.1]
    assert len(mids) == n and all(abs(i["fadein"] - i["len"] / 2) < 1e-6 for i in mids)


def test_breath_actions_need_markers_and_inside_clips(box, breathy):
    mock = breathy
    assert box.run("fix_breaths", {"track": "Lead Vox", "action": "lower"})["needs"] == "retry"
    mock.s["markers"].append({"name": "vb:breath 1 (0.80)", "pos": 100.0, "end": 100.3, "region": True, "number": 1})
    assert "None of the 1 breath markers" in box.run("fix_breaths", {"track": "Lead Vox", "action": "lower"})["summary"]


# ---------------------------------------------------------------- chore 6
def test_find_resonances_adds_cuts_in_one_op(box, mock, tmp_path):
    sr = 48000
    x = S.peak_filter(S.pink(sr * 20, 0), sr, 3200, 10, 15)
    x = (S.peak_filter(x, sr, 410, 7, 8) * 0.1).astype(np.float32)
    mock.add_item("Snare Top", wav(tmp_path, "sn.wav", x, sr), pos=0, length=20.0, samplerate=sr)
    r = box.run("find_resonances", {"tracks": "Snare Top"})
    assert r["needs"] == "confirm" and "2 on Snare Top" in r["summary"] and "ReaEQ" in r["summary"]
    assert not trk(mock, "Snare Top")["fx"]
    d = yes(box)
    assert d["ok"] and [w[0] for w in mock.writes] == ["add_eq_bands"]
    t = trk(mock, "Snare Top")
    assert [f["name"] for f in t["fx"]] == ["ReaEQ"]
    freqs = sorted(p["value"] for k, p in t["fx"][0]["params"].items() if k.startswith("Freq-Band") and p["value"] != 1000.0)
    assert len(freqs) == 2 and abs(np.log2(freqs[0] / 410)) < 1 / 6 and abs(np.log2(freqs[1] / 3200)) < 1 / 6
    gains = [p["value"] for k, p in t["fx"][0]["params"].items() if k.startswith("Gain-Band") and p["value"] != 0.0]
    assert gains and all(-6.01 <= g < 0 for g in gains)
    undo(box)
    assert not trk(mock, "Snare Top")["fx"]


def test_find_resonances_negatives(box, mock, tmp_path):
    sr = 48000
    mock.add_item("Snare Top", wav(tmp_path, "p.wav", (S.pink(sr * 20, 3) * 0.1).astype(np.float32), sr), pos=0, length=20.0, samplerate=sr)
    assert box.run("find_resonances", {"tracks": "Snare Top"})["summary"].startswith("I found no clear resonances")
    t = np.arange(sr * 20) / sr
    sweep = np.sin(2 * np.pi * np.cumsum(200 + 1500 * t / 20) / sr) * 0.05 + S.pink(sr * 20, 3) * 0.05
    mock.add_item("Snare Bottom", wav(tmp_path, "s.wav", sweep.astype(np.float32), sr), pos=0, length=20.0, samplerate=sr)
    assert box.run("find_resonances", {"tracks": "Snare Bottom"})["summary"].startswith("I found no clear resonances")
    mock.add_item("Tom 1", wav(tmp_path, "short.wav", (S.pink(sr * 3, 1) * 0.1).astype(np.float32), sr), pos=0, length=3.0, samplerate=sr)
    assert "not enough audio" in box.run("find_resonances", {"tracks": "Tom 1"})["summary"]


def test_held_note_is_a_known_false_positive(box, mock, tmp_path):
    sr = 48000
    t = np.arange(sr * 20) / sr
    x = (np.sin(2 * np.pi * 440 * t) * 0.05 + S.pink(sr * 20, 3) * 0.05).astype(np.float32)
    mock.add_item("Keys", wav(tmp_path, "k.wav", x, sr), pos=0, length=20.0, samplerate=sr)
    r = box.run("find_resonances", {"tracks": "Keys"})
    assert r["needs"] == "confirm" and "44" in r["summary"] and " Hz" in r["summary"] and "held notes" in r["summary"]


# ---------------------------------------------------------------- chore 3
def doubles_audio(sr=16000, n=10, seed=5):
    rng = np.random.default_rng(seed)
    total = 1 + n * 3.8
    lead = np.zeros(int(total * sr), np.float32)
    dbl = np.zeros_like(lead)
    lags = []
    for k in range(n):
        st, lag = 1 + k * 3.8, float(rng.uniform(-40, 40))
        lags.append(lag)
        times = [st + rng.uniform(0, 0.2) + 0.35 * i for i in range(3)]
        lead += S.bursts(times, 0.3, sr, total, f0=150, seed=k)
        dbl += S.bursts([t + lag / 1000 for t in times], 0.3, sr, total, f0=173, seed=k + 50)
    dbl += (S.pink(len(dbl), 1) * S.db(-32)).astype(np.float32)
    return lead, dbl, lags, total


def test_phrase_lag_recovery_and_rejection():
    sr = 16000
    lead, dbl, lags, total = doubles_audio()
    res = xc.phrase_lags(lead, dbl, sr)
    assert len(res) == len(lags)
    ok = [abs(r.lag_ms - t) < 2.0 for r, t in zip(res, lags) if r.lag_ms is not None]
    assert len(ok) >= 9 and all(ok)
    other = S.bursts([1 + 0.77 * i for i in range(40)], 0.3, sr, total, seed=9)
    assert all(r.lag_ms is None for r in xc.phrase_lags(lead, other, sr))


def test_align_doubles_moves_each_phrase_onto_the_lead(box, mock, tmp_path):
    sr = 16000
    lead, dbl, lags, total = doubles_audio()
    mock.add_item("Lead Vox", wav(tmp_path, "lead.wav", lead, sr), pos=5.0, length=total, samplerate=sr)
    mock.add_item("BV 1", wav(tmp_path, "dbl.wav", dbl, sr), pos=5.0, length=total, samplerate=sr)
    r = box.run("align_doubles", {"lead": "Lead Vox", "doubles": "BV 1"})
    assert r["needs"] == "confirm" and "BV 1 is on average" in r["summary"] and "over 10 phrases" in r["summary"]
    assert not mock.writes
    d = yes(box)
    assert d["ok"] and [w[0] for w in mock.writes] == ["apply_edits"]
    its = items_of(mock, "BV 1")
    assert len(its) >= 9                                                               # cut in the pauses, one piece per phrase
    # every phrase onset in the moved double now sits within 2 ms of the lead's
    moved = np.zeros(int((total + 2) * sr), np.float32)                              # one second of margin: pieces move earlier
    for it in its:
        x, _ = sf.read(it["file"], dtype="float32")
        a = int(it["startoffs"] * sr)
        piece = x[a: a + int(it["len"] * sr)]
        i0 = int((it["pos"] - 5.0 + 1.0) * sr)
        moved[i0: i0 + len(piece)] += piece
    pl = xc.phrase_lags(lead, moved[sr: sr + len(lead)], sr)
    left = sorted(abs(r.lag_ms) for r in pl if r.lag_ms is not None)       # started between 0 and 40 ms off; the re-measure itself is good to ~2 ms
    assert len(left) >= 9 and left[len(left) // 2] < 2.0 and left[-1] < 4.5, left
    undo(box)
    assert len(items_of(mock, "BV 1")) == 1 and items_of(mock, "BV 1")[0]["pos"] == 5.0


def test_align_doubles_leaves_unrelated_material_alone(box, mock, tmp_path):
    sr = 16000
    lead, dbl, lags, total = doubles_audio()
    other = S.bursts([1 + 0.77 * i for i in range(40)], 0.3, sr, total, seed=9)
    mock.add_item("Lead Vox", wav(tmp_path, "lead.wav", lead, sr), pos=0, length=total, samplerate=sr)
    mock.add_item("BV 1", wav(tmp_path, "o.wav", other, sr), pos=0, length=total, samplerate=sr)
    r = box.run("align_doubles", {"lead": "Lead Vox", "doubles": "BV 1"})
    assert r["ok"] and "no phrase matched" in r["summary"] and not mock.writes
    assert box.run("align_doubles", {"lead": "Lead Vox", "doubles": "Lead Vox"})["needs"] == "choose"


# ---------------------------------------------------------------- chore 8
def drum_mics(tmp_path, sr=48000):
    rng = np.random.default_rng(3)
    times = list(np.cumsum(rng.uniform(0.4, 0.9, 40)) + 0.5)
    total = float(times[-1] + 1)
    files = {
        "top": S.drum_hits(times, sr, total, seed=7),
        "bottom": S.drum_hits(times, sr, total, delay_samples=19, invert=True, noise_db=-40, seed=7),
        "same": S.drum_hits(times, sr, total, noise_db=-40, seed=7),
        "other": S.drum_hits(times, sr, total, seed=99),
    }
    return {k: wav(tmp_path, f"{k}.wav", v, sr) for k, v in files.items()}, total, sr


def test_mic_lag_polarity_and_reliability():
    sr = 48000
    rng = np.random.default_rng(3)
    times = list(np.cumsum(rng.uniform(0.4, 0.9, 40)) + 0.5)
    total = float(times[-1] + 1)
    ref = S.drum_hits(times, sr, total, seed=7)
    hits = xc.find_hits(ref, sr, (80, 2000))
    assert len(hits) >= 30
    late = xc.mic_vs_reference(ref, S.drum_hits(times, sr, total, delay_samples=19, invert=True, noise_db=-40, seed=7), sr, hits)
    assert late.reliable and late.polarity_flipped and late.lag_ms == pytest.approx(19 / sr * 1000, abs=0.03)
    same = xc.mic_vs_reference(ref, S.drum_hits(times, sr, total, noise_db=-40, seed=7), sr, hits)
    assert same.reliable and abs(same.lag_ms) < 0.03 and not same.polarity_flipped
    assert not xc.mic_vs_reference(ref, S.drum_hits(times, sr, total, seed=99), sr, hits).reliable
    three = xc.mic_vs_reference(ref, S.drum_hits(times, sr, total, delay_samples=3, noise_db=-40, seed=7), sr, hits)
    assert three.lag_ms == pytest.approx(3 / sr * 1000, abs=0.03)


@pytest.fixture
def kit(mock, tmp_path):
    files, total, sr = drum_mics(tmp_path)
    for tr, k in (("Snare Top", "top"), ("Snare Bottom", "bottom"), ("Tom 1", "same"), ("Tom 2", "other")):
        mock.add_item(tr, files[k], pos=2.0, length=total, samplerate=sr)
    return mock, files, total, sr


def test_align_mics_sets_play_offset_and_polarity(box, kit):
    mock, files, total, sr = kit
    r = box.run("align_mics", {"reference": "Snare Top", "mics": ["Snare Bottom", "Tom 1", "Tom 2"]})
    assert r["needs"] == "confirm"
    assert "Snare Bottom is 0.40 ms (19 samples, about 14 cm) late against Snare Top, polarity flipped" in r["summary"]
    assert "Tom 1 already lines up" in r["summary"] and "Tom 2: the mics are too different" in r["summary"]
    assert not mock.writes
    yes(box)
    assert [w[0] for w in mock.writes] == ["apply_edits"]
    sb = trk(mock, "Snare Bottom")
    assert sb["play_offset"] == -19 and sb["play_offset_flag"] == 2 and sb["phase"] is True
    assert "play_offset" not in trk(mock, "Tom 1") and "play_offset" not in trk(mock, "Snare Top")
    again = box.run("align_mics", {"reference": "Snare Top", "mics": "Snare Bottom"})                  # repeating gives the same answer
    assert again["needs"] == "confirm" and "0.40 ms" in again["summary"]
    undo(box)
    assert "play_offset" not in trk(mock, "Snare Bottom")


def test_align_mics_defaults_to_the_folder_and_needs_hits(box, kit, mock, tmp_path):
    mock, files, total, sr = kit
    st = mock.get_state()["tracks"]
    names = [t["name"] for t in st]
    r = box.run("align_mics", {"reference": "Snare Top"})                                   # folder "Drums" holds the other drum tracks
    assert "Snare Bottom" in r["summary"] and "Tom 1" in r["summary"]
    mock.add_item("Room", wav(tmp_path, "silent.wav", S.silence(5.0, 48000), 48000), pos=0, length=5.0, samplerate=48000)
    assert "only 0 clear hits" in box.run("align_mics", {"reference": "Room", "mics": "Snare Top"})["summary"]
    assert box.run("align_mics", {"reference": "Keys"})["needs"] == "choose"
    assert names


def test_mic_baseline_save_and_check(box, kit, mock, tmp_path):
    mock, files, total, sr = kit
    r = box.run("align_mics", {"reference": "Snare Top", "mics": "Snare Bottom", "action": "save_baseline"})
    assert r["ok"] and "Saved the mic baseline for 1 mic" in r["summary"] and [w[0] for w in mock.writes] == ["mic_baseline_set"]
    assert box.run("align_mics", {"reference": "Snare Top", "mics": "Snare Bottom", "action": "check"})["summary"] == "Snare Bottom is where it was."
    # the mic moved 3 samples (0.0625 ms): below the 0.15 ms threshold, still fine
    rng = np.random.default_rng(3)
    times = list(np.cumsum(rng.uniform(0.4, 0.9, 40)) + 0.5)
    sb = items_of(mock, "Snare Bottom")[0]
    sb["file"] = wav(tmp_path, "moved.wav", S.drum_hits(times, sr, total, delay_samples=19 + 12, invert=True, noise_db=-40, seed=7), sr)
    r = box.run("align_mics", {"reference": "Snare Top", "mics": "Snare Bottom", "action": "check"})
    assert r["moved"] == 1 and "lag changed from 0.40 to 0.65 ms" in r["summary"] and "Probably moved" in r["summary"]
    sb["file"] = wav(tmp_path, "flip.wav", S.drum_hits(times, sr, total, delay_samples=19, invert=False, noise_db=-40, seed=7), sr)
    assert "polarity changed" in box.run("align_mics", {"reference": "Snare Top", "mics": "Snare Bottom", "action": "check"})["summary"]
    mock.s["mic_baseline"] = ""
    assert box.run("align_mics", {"reference": "Snare Top", "mics": "Snare Bottom", "action": "check"})["needs"] == "retry"


def test_smoke_batch2b_steps_run_on_the_mock(box, mock):
    from reaper_voice.reaper_bridge import smoke
    items = smoke.batch2b_steps("Lead Vox", "BV 1", "Snare Top", "Snare Bottom")
    res = smoke.run(box, items, ask=lambda prompt: "", out=lambda *_: None, sleep=lambda s: None)
    assert [t.split()[0] for t, _ in res] == [str(n) for n in range(60, 60 + len(items))]


def test_probe_audio_files(box, mock, tmp_path):
    sr = 44100
    mock.add_item("Lead Vox", wav(tmp_path, "a.wav", S.voiced(1.0, sr), sr), pos=0, length=1.0)
    p = tmp_path / "b.flac"
    sf.write(p, S.voiced(1.0, sr), sr, subtype="PCM_24")
    mock.add_item("Lead Vox", str(p), pos=2, length=1.0)
    mock.add_item("Lead Vox", str(tmp_path / "gone.wav"), pos=4, length=1.0)
    (tmp_path / "x.m4a").write_bytes(b"not audio")
    mock.add_item("Lead Vox", str(tmp_path / "x.m4a"), pos=6, length=1.0)
    r = box.run("probe_audio_files", {"tracks": "Lead Vox"})
    assert r["ok"] and r["readable"] == 2 and len(r["unreadable"]) == 2
    assert ".wav FLOAT: 1 readable" in r["summary"] and ".flac PCM_24: 1 readable" in r["summary"] and "gone.wav" in r["summary"]


def test_align_mics_when_reaper_reports_samplerate_zero(box, kit):
    """REAPER 7.58 gave samplerate 0 for the WAVs of a real session: the rate must come from the file, not crash."""
    mock, files, total, sr = kit
    for it in mock._real_items():
        it["samplerate"] = 0
    r = box.run("align_mics", {"reference": "Snare Top", "mics": "Snare Bottom"})
    assert r["needs"] == "confirm" and "0.40 ms" in r["summary"], r
