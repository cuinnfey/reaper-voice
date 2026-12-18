"""Is a stereo clip really stereo? (design section 8) And how much gain keeps the level when it becomes mono.

Over frames louder than -50 dBFS: Pearson correlation r of L and R, and side/mid ratio S/M = 20*log10(rms(L-R)/rms(L+R)).
  dual_mono   r > 0.98 and S/M < -30 dB      -> clips set to mono downmix
  near_mono   r > 0.9  and S/M < -20 dB      -> clips set to mono downmix
  one_sided   one channel > 40 dB below the other -> clips play only the live channel
  true_stereo otherwise                       -> width 0 on the track
Level match is energy only (not loudness weighted): shortcut, revisit if it sounds wrong on bass-heavy material."""
from __future__ import annotations

import math

import numpy as np

from ..envelopes import pan_gains

FRAME = 1024


def _active(x: np.ndarray, floor_db: float = -50.0) -> np.ndarray:
    """Rows of the (frames, 2) array that sit in loud frames."""
    n = len(x) // FRAME
    if n == 0:
        return x
    f = x[: n * FRAME].reshape(n, FRAME, 2)
    lvl = 10 * np.log10(np.maximum((f ** 2).mean(axis=(1, 2)), 1e-20))
    keep = f[lvl > floor_db]
    return keep.reshape(-1, 2) if keep.size else np.zeros((0, 2), x.dtype)


def classify(x: np.ndarray) -> dict:
    """x: (frames, 2). Returns {kind, r, side_mid_db, live} (live = 'left'/'right' for one_sided)."""
    if x.ndim != 2 or x.shape[1] < 2:
        return {"kind": "mono_source", "r": 1.0, "side_mid_db": -240.0, "live": None}
    a = _active(x[:, :2].astype(np.float64))
    if len(a) < 100:
        return {"kind": "silent", "r": 0.0, "side_mid_db": 0.0, "live": None}
    L, R = a[:, 0], a[:, 1]
    rl, rr = math.sqrt(float(np.mean(L * L))), math.sqrt(float(np.mean(R * R)))
    if min(rl, rr) < 1e-12 or 20 * math.log10(max(rl, rr) / max(min(rl, rr), 1e-12)) > 40:
        return {"kind": "one_sided", "r": 0.0, "side_mid_db": 0.0, "live": "left" if rl >= rr else "right"}
    r = float(np.corrcoef(L, R)[0, 1])
    side, mid = math.sqrt(float(np.mean((L - R) ** 2))), math.sqrt(float(np.mean((L + R) ** 2)))
    sm = 20 * math.log10(side / mid) if side > 0 and mid > 0 else (-240.0 if side == 0 else 240.0)
    kind = "dual_mono" if r > 0.98 and sm < -30 else "near_mono" if r > 0.9 and sm < -20 else "true_stereo"
    return {"kind": kind, "r": round(r, 3), "side_mid_db": round(sm, 1), "live": None}


def match_gain_db(x: np.ndarray, how: str, pan: float, law: float, lo: float = -6.0, hi: float = 6.0) -> float:
    """Gain that keeps the energy the same: before = L and R played as they are; after = the mono signal (downmix,
    one channel, or width 0 which sums to (L+R)/2) through the pan law at `pan`."""
    a = _active(x[:, :2].astype(np.float64)) if x.ndim == 2 and x.shape[1] >= 2 else None
    if a is None or len(a) < 100:
        return 0.0
    L, R = a[:, 0], a[:, 1]
    before = float(np.mean(L * L + R * R))
    mono = L if how == "left" else R if how == "right" else (L + R) / 2
    gl, gr = pan_gains(pan, law)
    after = float(np.mean(mono * mono)) * (gl * gl + gr * gr)
    if after <= 0 or before <= 0:
        return 0.0
    return max(lo, min(hi, 10 * math.log10(before / after)))
