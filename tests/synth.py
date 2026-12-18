"""Seeded synthetic audio for the analysis tests. No recordings, no network."""
from __future__ import annotations

import numpy as np
from scipy.signal import butter, sosfilt


def db(x: float) -> float:
    return 10 ** (x / 20)


def voiced(dur: float, sr: int, f0: float = 180.0, level_db: float = -20.0, seed: int = 0) -> np.ndarray:
    """Harmonic tone with vibrato and a soft attack/release, peak-ish level `level_db` (RMS)."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(dur * sr)) / sr
    ph = 2 * np.pi * np.cumsum(f0 * (1 + 0.01 * np.sin(2 * np.pi * 5.5 * t + rng.uniform(0, 6))) / sr)
    x = sum(np.sin(h * ph) / h for h in range(1, 12))
    env = np.minimum(1, np.minimum(t / 0.03, (dur - t) / 0.05))
    x = x * env
    return (x / np.sqrt(np.mean(x ** 2)) * db(level_db)).astype(np.float32)


def breath(dur: float, sr: int, level_db: float, seed: int = 1) -> np.ndarray:
    """Band-passed noise (1 to 6 kHz), smooth envelope, RMS `level_db`."""
    rng = np.random.default_rng(seed)
    n = int(dur * sr)
    x = sosfilt(butter(4, [1000, 6000], "bandpass", fs=sr, output="sos"), rng.normal(size=n))
    t = np.arange(n) / sr
    x = x * np.minimum(1, np.minimum(t / 0.06, (dur - t) / 0.08))
    return (x / np.sqrt(np.mean(x ** 2)) * db(level_db)).astype(np.float32)


def silence(dur: float, sr: int, floor_db: float = -70.0, seed: int = 2) -> np.ndarray:
    return (np.random.default_rng(seed).normal(size=int(dur * sr)) * db(floor_db)).astype(np.float32)


def concat(parts: list[np.ndarray]) -> np.ndarray:
    return np.concatenate(parts).astype(np.float32)


def pink(n: int, seed: int = 0) -> np.ndarray:
    """1/f noise, unit RMS."""
    rng = np.random.default_rng(seed)
    f = np.fft.rfft(rng.normal(size=n))
    f[1:] /= np.sqrt(np.arange(1, len(f)))
    x = np.fft.irfft(f, n)
    return x / np.std(x)


def peak_filter(x: np.ndarray, sr: int, f0: float, gain_db: float, q: float) -> np.ndarray:
    """RBJ peaking biquad: adds a resonance of `gain_db` at f0."""
    from scipy.signal import lfilter
    A = 10 ** (gain_db / 40)
    w0 = 2 * np.pi * f0 / sr
    al = np.sin(w0) / (2 * q)
    b = [1 + al * A, -2 * np.cos(w0), 1 - al * A]
    a = [1 + al / A, -2 * np.cos(w0), 1 - al / A]
    return lfilter(b, a, x)


def bursts(times: list[float], dur: float, sr: int, total: float, f0: float = 150.0, seed: int = 0, level_db: float = -12.0,
           attack: float = 0.004) -> np.ndarray:
    """Syllable-like bursts (fast attack, exponential decay, harmonic tone) starting at `times`."""
    out = np.zeros(int(total * sr), np.float32)
    rng = np.random.default_rng(seed)
    t = np.arange(int(dur * sr)) / sr
    for k, st in enumerate(times):
        ph = rng.uniform(0, 6)
        x = sum(np.sin(2 * np.pi * h * f0 * t + ph * h) / h for h in range(1, 10))
        x = x * np.minimum(1, t / attack) * np.exp(-t / (dur / 3))
        i = int(st * sr)
        n = min(len(x), len(out) - i)
        if n > 0:
            out[i:i + n] += (x[:n] / np.max(np.abs(x)) * db(level_db)).astype(np.float32)
    return out


def drum_hits(times: list[float], sr: int, total: float, delay_samples: int = 0, invert: bool = False, noise_db: float = -60.0,
              seed: int = 0, ring: float = 0.08) -> np.ndarray:
    """Decaying band-limited noise bursts (snare-like). The same seed gives the same hits, so a delayed or inverted copy
    is a second mic on the same drum."""
    rng = np.random.default_rng(seed)
    out = np.zeros(int(total * sr) + delay_samples + 10, np.float32)
    n = int(ring * sr)
    sos = butter(2, [150, 4000], "bandpass", fs=sr, output="sos")
    for st in times:
        x = sosfilt(sos, rng.normal(size=n)) * np.exp(-np.arange(n) / (0.02 * sr))
        x = x / np.max(np.abs(x)) * 0.5
        i = int(st * sr) + delay_samples
        out[i:i + n] += (-x if invert else x).astype(np.float32)
    out = out[: int(total * sr)]
    mic_noise = np.random.default_rng(seed + 100 + delay_samples).normal(size=len(out)) * db(noise_db)
    return (out + mic_noise).astype(np.float32)
