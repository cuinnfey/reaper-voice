"""Resonance finder (design section 7): narrow peaks that stay in the same place over the whole material.

Welch spectrum per 2 s segment -> log frequency axis (48 points per octave, 80 Hz to 12 kHz) -> residual over a
running-median baseline -> peaks that are narrow (Q of 4 or more) and present in at least 60% of the segments.
Known false positives: sustained synth pads, organs, drones (a held note is a steady narrow peak)."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.ndimage import median_filter, uniform_filter1d
from scipy.signal import find_peaks, welch

PER_OCT = 48
F_LO, F_HI = 80.0, 12000.0
SEG_S = 2.0
PERSIST = 0.6


@dataclass
class Resonance:
    freq_hz: float
    prominence_db: float
    q: float
    persistence: float
    gain_db: float                 # proposed cut (negative)
    band_type: str                 # band | notch


def log_axis() -> np.ndarray:
    n = int(math.log2(F_HI / F_LO) * PER_OCT) + 1
    return F_LO * 2 ** (np.arange(n) / PER_OCT)


def segment_spectra(x: np.ndarray, sr: int, max_segments: int = 60, floor_db: float = -50.0) -> np.ndarray:
    """(segments, axis points) spectra in dB for the audible 2 s segments of x (evenly spread when there are many)."""
    n = int(SEG_S * sr)
    starts = list(range(0, max(0, len(x) - n + 1), n))
    if len(starts) > max_segments:
        starts = [starts[i] for i in np.linspace(0, len(starts) - 1, max_segments).astype(int)]
    axis, out = log_axis(), []
    for s in starts:
        seg = x[s:s + n].astype(np.float64)
        if 20 * math.log10(max(float(np.sqrt(np.mean(seg ** 2))), 1e-12)) < floor_db:
            continue
        f, p = welch(seg, sr, window="hann", nperseg=min(8192, len(seg)), noverlap=min(4096, len(seg) // 2))
        out.append(np.interp(axis, f, 10 * np.log10(np.maximum(p, 1e-20))))
    return np.array(out)


def find_resonances(x: np.ndarray, sr: int, max_bands: int = 4, min_prominence_db: float = 6.0) -> tuple[list[Resonance], str | None]:
    """(resonances, problem). problem is set when there is not enough audio to say anything (under 8 s of audible material)."""
    spec = segment_spectra(x, sr)
    if len(spec) * SEG_S < 8:
        return [], "not enough audio: I need at least 8 seconds of audible material"
    axis = log_axis()
    base_w = PER_OCT + 1                                   # +-1/2 octave
    fine = uniform_filter1d(spec, size=PER_OCT // 12, axis=1, mode="nearest")
    base = median_filter(spec, size=(1, base_w), mode="nearest")
    resid = fine - base
    med = np.median(resid, axis=0)                         # a steady peak survives the median over segments
    peaks, props = find_peaks(med, prominence=min_prominence_db)
    out: list[Resonance] = []
    for k, i in enumerate(peaks):
        # width at half the prominence, in axis points -> bandwidth in Hz
        left = i
        half = med[i] - props["prominences"][k] / 2
        while left > 0 and med[left] > half:
            left -= 1
        right = i
        while right < len(med) - 1 and med[right] > half:
            right += 1
        bw = axis[right] - axis[left]
        q = float(axis[i] / bw) if bw > 0 else 99.0
        near = slice(max(0, i - PER_OCT // 12), min(len(med), i + PER_OCT // 12 + 1))
        pers = float(np.mean(resid[:, near].max(axis=1) >= min_prominence_db / 2))
        if q < 4 or pers < PERSIST:
            continue
        resid_db = float(props["prominences"][k])
        gain = -min(0.6 * resid_db, 6.0)
        out.append(Resonance(round(float(axis[i]), 1), round(resid_db, 1), round(min(max(q, 4.0), 16.0), 1), round(pers, 2),
                             round(gain, 1), "notch" if resid_db > 12 else "band"))
    out.sort(key=lambda r: -r.prominence_db)
    kept: list[Resonance] = []
    for r in out:                                          # no two closer than 1/3 octave
        if all(abs(math.log2(r.freq_hz / k.freq_hz)) >= 1 / 3 for k in kept):
            kept.append(r)
    return kept[:max_bands], None
