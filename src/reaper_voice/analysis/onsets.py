"""Drum hit times for audio quantize (design section 12): where each hit starts, just before its attack.

Band-pass by role -> 1 ms envelope -> a rise of 10 dB or more over 8 ms -> the point where the envelope reaches 20% of the
hit's peak -> back to the last zero crossing within 10 ms before it (the pre-transient point). Hits closer than 40 ms
are one hit (a flam or a double trigger)."""
from __future__ import annotations

import numpy as np
from scipy.signal import butter, sosfiltfilt

BANDS = {"kick": (40.0, 400.0), "snare": (150.0, 5000.0), "generic": (100.0, 8000.0)}


def band_for(name: str) -> tuple[float, float]:
    n = name.lower()
    return BANDS["kick"] if "kick" in n or "bd" in n.split() else BANDS["snare"] if "snare" in n or "sn" in n.split() else BANDS["generic"]


def detect(x: np.ndarray, sr: int, band: tuple[float, float] = BANDS["generic"], min_gap_s: float = 0.04,
           rise_db: float = 10.0) -> list[float]:
    """Hit start times in seconds from the start of x."""
    if len(x) < sr * 0.05:
        return []
    hi = min(band[1], sr * 0.45)
    y = sosfiltfilt(butter(2, [band[0], hi], "bandpass", fs=sr, output="sos"), x.astype(np.float64))
    hop = max(1, int(sr * 0.001))
    m = len(y) // hop
    env = np.sqrt((y[: m * hop].reshape(m, hop) ** 2).mean(axis=1))
    d = 20 * np.log10(np.maximum(env, 1e-7))
    floor = float(np.percentile(d, 30))
    look = 8
    hits: list[float] = []
    i = look
    while i < m - 1:
        if d[i] - d[i - look] >= rise_db and d[i] > floor + 15:
            j = i
            while j + 1 < m and env[j + 1] >= env[j]:             # climb to the peak of this hit
                j += 1
            peak = env[j]
            k = i - look
            while k < j and env[k] < 0.2 * peak:                   # first point at 20% of the peak
                k += 1
            s0 = k * hop
            seg = x[max(0, s0 - int(0.01 * sr)): s0 + 1]
            zc = np.where(np.diff(np.signbit(seg)))[0]
            start = (max(0, s0 - int(0.01 * sr)) + int(zc[-1]) + 1) if zc.size else s0
            t = start / sr
            if not hits or t - hits[-1] >= min_gap_s:
                hits.append(t)
            i = j + int(min_gap_s * 1000)
        else:
            i += 1
    return hits


def plan_shifts(hits: list[float], grid_s_at, strength: float, min_move_s: float = 0.003, doubt_frac: float = 0.4) -> list[dict]:
    """grid_s_at(t) -> (nearest grid time, grid step in s). Returns per hit {t, target, shift, doubtful, moved}."""
    out = []
    for t in hits:
        g, step = grid_s_at(t)
        full = g - t
        doubtful = abs(full) > doubt_frac * step
        shift = 0.0 if doubtful or abs(full) < min_move_s else strength * full
        out.append({"t": t, "target": g, "shift": shift, "doubtful": doubtful, "moved": shift != 0.0})
    return out
