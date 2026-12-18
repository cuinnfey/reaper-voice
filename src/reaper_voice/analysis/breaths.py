"""Breath finder (design section 3). Pure numpy on a mono signal. Starting values, not tuned on real vocals: the tool
only marks regions and the user reviews them before anything is changed.

Voiced frame: clear pitch (normalised autocorrelation) and not quiet. Breath candidate: no pitch, noisy (flat) and bright,
between 14 and 40 dB under the phrase level, 120 to 900 ms long, next to a voiced frame."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import resample_poly

SR = 16000
FRAME, HOP = int(0.025 * SR), int(0.010 * SR)
SENS = {"low": 0.7, "normal": 0.5, "high": 0.3}                  # minimum score kept
MIN_LEN, MAX_LEN, MERGE_GAP, NEAR_VOICE, PAD = 0.12, 0.9, 0.06, 0.25, 0.015


@dataclass
class Breath:
    start: float          # seconds from the start of the signal
    end: float
    score: float


def _frames(x: np.ndarray) -> np.ndarray:
    n = 1 + max(0, (len(x) - FRAME) // HOP)
    idx = np.arange(FRAME)[None, :] + HOP * np.arange(n)[:, None]
    return x[np.minimum(idx, len(x) - 1)] if len(x) else np.zeros((0, FRAME))


def features(x: np.ndarray) -> dict:
    """Per frame: rms_db, pitch (0..1), flat (0..1), hf (0..1)."""
    f = _frames(x.astype(np.float64))
    if f.shape[0] == 0:
        z = np.zeros(0)
        return {"rms_db": z, "pitch": z, "flat": z, "hf": z}
    rms = np.sqrt((f * f).mean(axis=1))
    rms_db = 20 * np.log10(np.maximum(rms, 1e-9))
    w = f * np.hanning(FRAME)
    spec = np.abs(np.fft.rfft(w, n=1024, axis=1)) ** 2
    # pitch strength: peak of the normalised autocorrelation for lags of 70..500 Hz
    ac = np.fft.irfft(spec, axis=1)
    ac = ac / np.maximum(ac[:, :1], 1e-12)
    lo, hi = int(SR / 500), int(SR / 70)
    pitch = np.clip(ac[:, lo:hi].max(axis=1), 0, 1)
    freqs = np.fft.rfftfreq(1024, 1 / SR)
    band = (freqs >= 1000) & (freqs <= 8000)
    p = spec[:, band] + 1e-12
    flat = np.exp(np.log(p).mean(axis=1)) / p.mean(axis=1)
    hf = spec[:, freqs >= 2000].sum(axis=1) / np.maximum(spec.sum(axis=1), 1e-12)
    return {"rms_db": rms_db, "pitch": pitch, "flat": flat, "hf": hf}


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    d = np.diff(np.concatenate([[0], mask.astype(int), [0]]))
    return list(zip(np.where(d == 1)[0], np.where(d == -1)[0]))      # [start, end) in frames


def find_breaths(x: np.ndarray, sr: int, sensitivity: str = "normal") -> list[Breath]:
    """Breaths in `x` (mono). Times are seconds from the start of `x`."""
    if sr != SR:
        from math import gcd
        g = gcd(int(sr), SR)
        x = resample_poly(x, SR // g, int(sr) // g)
    ft = features(x)
    n = len(ft["rms_db"])
    if n < 10:
        return []
    voiced = (ft["pitch"] > 0.5) & (ft["rms_db"] > -50)
    if voiced.sum() < 5:
        return []
    level = float(np.median(ft["rms_db"][voiced]))
    rms = ft["rms_db"]
    cand = (ft["pitch"] < 0.35) & (rms < level - 14) & (rms > level - 40) & (ft["flat"] > 0.2) & (ft["hf"] > 0.3)
    runs = _runs(cand)
    merged: list[list[int]] = []
    for a, b in runs:
        if merged and (a - merged[-1][1]) * HOP / SR < MERGE_GAP:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    near = int(NEAR_VOICE * SR / HOP)
    out = []
    for a, b in merged:
        dur = (b - a) * HOP / SR + (FRAME - HOP) / SR
        if dur < MIN_LEN or dur > MAX_LEN:
            continue
        lo, hi = max(0, a - near), min(n, b + near)
        if not (voiced[lo:a].any() or voiced[b:hi].any()):
            continue
        seg = slice(a, b)
        # score: how far inside each rule the run is, averaged
        s_pitch = 1 - float(ft["pitch"][seg].mean()) / 0.35
        s_flat = min(1.0, float(ft["flat"][seg].mean()) / 0.45)
        s_hf = min(1.0, float(ft["hf"][seg].mean()) / 0.6)
        gap = level - float(rms[seg].mean())
        s_lvl = max(0.0, min(1.0, 1 - abs(gap - 27) / 13))
        score = float(np.clip(0.25 * s_pitch + 0.25 * s_flat + 0.25 * s_hf + 0.25 * s_lvl, 0, 1))
        out.append(Breath(max(0.0, a * HOP / SR - PAD), b * HOP / SR + (FRAME - HOP) / SR + PAD, round(score, 2)))
    return [b for b in out if b.score >= SENS[sensitivity]]
