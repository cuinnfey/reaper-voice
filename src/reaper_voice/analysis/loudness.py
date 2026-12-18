"""ITU-R BS.1770 loudness for one channel (mono): K-weighting, 400 ms blocks with 75% overlap, absolute gate -70 LUFS and
relative gate -10 LU. About 60 lines of numpy/scipy so there is no extra dependency; pyloudnorm is only a test oracle."""
from __future__ import annotations

import math

import numpy as np
from scipy.signal import sosfilt


def _biquads(sr: int) -> np.ndarray:
    """The two K-weighting stages as second-order sections for any sample rate (coefficients as in pyloudnorm)."""
    out = []
    # stage 1: high shelf (+4 dB around 1.7 kHz)
    G, Q, fc = 3.999843853973347, 0.7071752369554196, 1681.974450955533
    K = math.tan(math.pi * fc / sr)
    Vh = 10 ** (G / 20)
    Vb = Vh ** 0.4996667741545416
    a0 = 1 + K / Q + K * K
    out.append([(Vh + Vb * K / Q + K * K) / a0, 2 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0,
                1.0, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0])
    # stage 2: high pass around 38 Hz
    Q, fc = 0.5003270373238773, 38.13547087602444
    K = math.tan(math.pi * fc / sr)
    a0 = 1 + K / Q + K * K
    out.append([1.0, -2.0, 1.0, 1.0, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0])
    return np.array(out)


def k_weight(x: np.ndarray, sr: int) -> np.ndarray:
    return sosfilt(_biquads(sr), np.asarray(x, np.float64))


def block_energies(x: np.ndarray, sr: int) -> np.ndarray:
    """Mean square of each 400 ms block (hop 100 ms) of the K-weighted signal."""
    y = k_weight(x, sr)
    n, hop = int(round(0.4 * sr)), int(round(0.1 * sr))
    if len(y) < n:
        return np.zeros(0)
    idx = np.arange(0, len(y) - n + 1, hop)
    c = np.concatenate([[0.0], np.cumsum(y * y)])
    return (c[idx + n] - c[idx]) / n


def lufs(x: np.ndarray, sr: int) -> float | None:
    """Gated integrated loudness in LUFS, or None when the signal is shorter than one block or entirely gated out."""
    e = block_energies(x, sr)
    if e.size == 0:
        return None
    l = -0.691 + 10 * np.log10(np.maximum(e, 1e-20))
    keep = e[l > -70]
    if keep.size == 0:
        return None
    rel = -0.691 + 10 * math.log10(keep.mean()) - 10
    keep = e[l > max(-70, rel)]
    if keep.size == 0:
        return None
    return float(-0.691 + 10 * math.log10(keep.mean()))


def rms_db(x: np.ndarray, floor_db: float = -50.0, frame: int = 480) -> float | None:
    """RMS in dBFS over frames louder than floor_db (for clips shorter than one block)."""
    n = len(x) // frame
    if n == 0:
        r = float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0
        v = 20 * math.log10(r) if r > 1e-12 else -240.0
        return v if v > floor_db else None
    f = np.asarray(x[: n * frame], np.float64).reshape(n, frame)
    d = 10 * np.log10(np.maximum((f * f).mean(axis=1), 1e-24))
    d = d[d > floor_db]
    return float(10 * math.log10(np.mean(10 ** (d / 10)))) if d.size else None


def peak_db(x: np.ndarray) -> float:
    p = float(np.max(np.abs(x))) if len(x) else 0.0
    return 20 * math.log10(p) if p > 1e-12 else -240.0


def measure(x: np.ndarray, sr: int, floor_db: float = -50.0) -> float | None:
    """Level of a clip's voiced part: gated LUFS for clips of 400 ms or more, plain RMS above the floor for shorter ones.
    None when it is below the floor (silence, room noise)."""
    v = lufs(x, sr) if len(x) >= 0.4 * sr else rms_db(x, floor_db)
    return v if v is not None and v > floor_db else None
