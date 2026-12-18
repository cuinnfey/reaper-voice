"""Timing analysis: phrases, envelope cross-correlation (doubles against a lead) and hit-based mic alignment (drum mics).

Doubles are compared by envelope, not waveform: two takes of one line have different pitch, so their waveforms do not
correlate. Mics are compared by waveform on drum hits, where the same sound reaches both."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.signal import butter, resample_poly, sosfiltfilt

SR_ENV = 16000


# ---------------------------------------------------------------------------------- envelopes and phrases
def envelope(x: np.ndarray, sr: int, step_s: float = 0.002, smooth_s: float = 0.006) -> np.ndarray:
    """Band-passed (300 to 4000 Hz) rectified envelope in dB-ish units: sqrt of the mean square per `step_s`, smoothed."""
    hi = min(4000, sr * 0.45)
    y = sosfiltfilt(butter(2, [300, hi], "bandpass", fs=sr, output="sos"), x.astype(np.float64)) if len(x) > 64 else x
    n = max(1, int(round(step_s * sr)))
    m = len(y) // n
    e = np.sqrt((y[: m * n].reshape(m, n) ** 2).mean(axis=1)) if m else np.zeros(0)
    k = max(1, int(round(smooth_s / step_s)))
    return np.convolve(e, np.ones(k) / k, mode="same") if len(e) else e


def phrases(x: np.ndarray, sr: int, min_gap_s: float = 0.3, rel_floor_db: float = -45.0) -> list[tuple[float, float]]:
    """(start, end) seconds of the stretches where the signal is above `rel_floor_db` of its median loud level,
    split by silences of at least `min_gap_s`."""
    step = 0.01
    e = envelope(x, sr, step, 0.03)
    if e.size == 0 or e.max() <= 0:
        return []
    db = 20 * np.log10(np.maximum(e, 1e-9))
    loud = np.median(db[db > db.max() - 40]) if np.any(db > db.max() - 40) else db.max()
    on = db > loud + rel_floor_db
    out, i, n = [], 0, len(on)
    while i < n:
        if on[i]:
            j = i
            while j < n:
                k = j
                while k < n and not on[k]:
                    k += 1
                if k - j >= int(min_gap_s / step) or k >= n:
                    break
                j = k + 1 if k < n else n
                while j < n and on[j]:
                    j += 1
            end = j
            while end > i and not on[end - 1]:
                end -= 1
            out.append((i * step, end * step))
            i = max(j, end) + 1
        else:
            i += 1
    return out


def _normalize(v: np.ndarray) -> np.ndarray:
    v = v - v.mean()
    s = np.sqrt((v * v).sum())
    return v / s if s > 0 else v


def xcorr_lag(a: np.ndarray, b: np.ndarray, max_lag: int) -> tuple[float, float, float]:
    """Lag of b against a in samples (positive = b is later), peak value (-1..1), peak-to-second-peak ratio.
    Both arrays are the same length; the lag is searched within +-max_lag with parabolic interpolation."""
    n = len(a)
    if n < 4 or len(b) != n:
        return 0.0, 0.0, 0.0
    na, nb = _normalize(a), _normalize(b)
    size = 1 << (2 * n - 1).bit_length()
    c = np.fft.irfft(np.fft.rfft(nb, size) * np.conj(np.fft.rfft(na, size)), size)
    lags = np.arange(-max_lag, max_lag + 1)
    cc = c[lags % size]
    i = int(np.argmax(np.abs(cc)))
    peak = float(cc[i])
    frac = 0.0
    if 0 < i < len(cc) - 1:
        y0, y1, y2 = cc[i - 1], cc[i], cc[i + 1]
        d = y0 - 2 * y1 + y2
        frac = 0.5 * (y0 - y2) / d if d != 0 else 0.0
    rest = np.abs(cc).copy()
    rest[max(0, i - 3): i + 4] = 0
    second = float(rest.max()) if rest.size else 0.0
    return float(lags[i] + frac), peak, (abs(peak) / second if second > 1e-9 else 99.0)


# ---------------------------------------------------------------------------------- doubles
@dataclass
class PhraseLag:
    start: float          # seconds on the lead's timeline
    end: float
    lag_ms: float | None  # positive = the double is late. None = too unclear
    confidence: float


def _window(x: np.ndarray, a: int, b: int) -> np.ndarray:
    """x[a:b] with zeros where the range falls outside x."""
    out = np.zeros(max(0, b - a), x.dtype)
    lo, hi = max(a, 0), min(b, len(x))
    if hi > lo:
        out[lo - a: hi - a] = x[lo:hi]
    return out


def phrase_lags(lead: np.ndarray, double: np.ndarray, sr: int, max_shift_ms: float = 60.0, min_peak: float = 0.5) -> list[PhraseLag]:
    """Per lead phrase, how late the double is. Both signals run on the same timeline (same start time and rate).
    Envelope and onset-strength (rise of the envelope) are each cross-correlated; the lags are blended by their peaks."""
    step = 0.002
    m = int(max_shift_ms / 1000 * sr)
    max_lag = int(round(max_shift_ms / 1000 / step))
    out = []
    for a, b in phrases(lead, sr):
        ia, ib = int(a * sr), int(b * sr)
        if ib - ia < int(0.15 * sr):
            out.append(PhraseLag(a, b, None, 0.0))
            continue
        lead_w = np.concatenate([np.zeros(m, lead.dtype), _window(lead, ia, ib), np.zeros(m, lead.dtype)])
        dbl_w = _window(double, ia - m, ib + m)
        ea, eb = envelope(lead_w, sr, step), envelope(dbl_w, sr, step)
        n = min(len(ea), len(eb))
        ea, eb = ea[:n], eb[:n]
        da, db_ = np.maximum(np.diff(ea, prepend=ea[:1]), 0), np.maximum(np.diff(eb, prepend=eb[:1]), 0)
        l1, p1, _ = xcorr_lag(ea, eb, max_lag)
        l2, p2, _ = xcorr_lag(da, db_, max_lag)
        w1, w2 = max(p1, 0.0), max(p2, 0.0)
        conf = max(w1, w2)
        lag = (l1 * w1 + l2 * w2) / max(w1 + w2, 1e-9)
        out.append(PhraseLag(a, b, round(lag * step * 1000, 1) if conf >= min_peak else None, round(float(conf), 2)))
    return out


# ---------------------------------------------------------------------------------- drum mics
def band_for(role_hint: str) -> tuple[float, float]:
    return (40.0, 400.0) if "kick" in role_hint.lower() else (80.0, 2000.0)


def find_hits(x: np.ndarray, sr: int, band: tuple[float, float], max_hits: int = 40, min_gap_s: float = 0.15) -> list[int]:
    """Sample index of the start of each clear hit: the envelope rises by more than 12 dB within 5 ms."""
    hi = min(band[1], sr * 0.45)
    y = sosfiltfilt(butter(2, [band[0], hi], "bandpass", fs=sr, output="sos"), x.astype(np.float64))
    n = max(1, int(sr * 0.001))
    m = len(y) // n
    e = np.sqrt((y[: m * n].reshape(m, n) ** 2).mean(axis=1))
    d = 20 * np.log10(np.maximum(e, 1e-7))
    floor = np.percentile(d, 20)
    cands = []
    for i in range(5, m - 1):
        if d[i + 1] - d[i - 5] > 12 and d[i + 1] > floor + 15 and d[i - 5] <= d[i - 6] + 12:
            cands.append((float(d[min(m - 1, i + 8)] if i + 8 < m else d[i]), i))
    cands.sort(reverse=True)
    picked: list[int] = []
    for lvl, i in cands:
        if all(abs(i - j) * n / sr >= min_gap_s for j in picked):
            picked.append(i)
        if len(picked) >= max_hits:
            break
    return sorted(i * n - n * 2 for i in picked if i * n - n * 2 >= 0)       # start a little before the rise


@dataclass
class MicResult:
    lag_ms: float | None          # positive = the mic is later than the reference
    polarity_flipped: bool
    rho: float                    # weighted median of the signed peaks
    spread_ms: float              # median absolute deviation of the per-hit lags
    hits_used: int
    reliable: bool
    why: str = ""


def _wmedian(v: np.ndarray, w: np.ndarray) -> float:
    o = np.argsort(v)
    cw = np.cumsum(w[o])
    return float(v[o][np.searchsorted(cw, cw[-1] / 2)])


def mic_vs_reference(ref: np.ndarray, mic: np.ndarray, sr: int, hits: list[int], max_ms: float = 8.0) -> MicResult:
    """Time and polarity of `mic` against `ref` (same sample rate, same start) from the hits found in `ref`."""
    pre, post, m = int(0.005 * sr), int(0.025 * sr), int(max_ms / 1000 * sr)
    lags, rhos = [], []
    for h in hits:
        a, b = h - pre, h + post
        if a - m < 0 or b + m > len(ref) or b + m > len(mic):
            continue
        # reference window and mic window, the mic window widened by the search range on both sides
        seg_ref = np.concatenate([np.zeros(m), ref[a:b], np.zeros(m)])
        seg_mic = mic[a - m: b + m]
        lag, peak, _ = xcorr_lag(seg_ref, seg_mic, m)
        lags.append(lag)
        rhos.append(peak)
    if len(lags) < 3:
        return MicResult(None, False, 0.0, 0.0, len(lags), False, f"I found only {len(lags)} usable hits")
    lags_a, rho_a = np.array(lags), np.array(rhos)
    w = np.abs(rho_a)
    lag = _wmedian(lags_a, w)
    rho = _wmedian(rho_a, w)
    mad = float(np.median(np.abs(lags_a - np.median(lags_a))))
    spread_ms = mad / sr * 1000
    reliable = abs(rho) >= 0.3 and spread_ms <= 0.3
    why = "" if reliable else ("the mics are too different (correlation under 0.3)" if abs(rho) < 0.3 else
                               "the lag changes from hit to hit (bleed or different mics)")
    return MicResult(round(lag / sr * 1000, 3), rho < 0, round(rho, 2), round(spread_ms, 3), len(lags), reliable, why)


def to_rate(x: np.ndarray, sr: int, target: int) -> np.ndarray:
    if sr == target:
        return x
    g = math.gcd(int(sr), int(target))
    return resample_poly(x, target // g, int(sr) // g)


def window_lags(lead: np.ndarray, double: np.ndarray, sr: int, max_shift_ms: float = 60.0, win_s: float = 0.4, hop_s: float = 0.2,
                min_peak: float = 0.5) -> list[tuple[float, float]]:
    """Inside the lead's phrases: (window centre in seconds, lag in ms) for each 400 ms window (hop 200 ms) that matches
    clearly. For stretch markers (align_doubles stretch=True)."""
    step = 0.002
    m = int(max_shift_ms / 1000 * sr)
    max_lag = int(round(max_shift_ms / 1000 / step))
    out = []
    for a, b in phrases(lead, sr):
        t = a
        while t + win_s <= b + 1e-9 or (t == a and b - a >= 0.15):
            ia, ib = int(t * sr), int(min(b, t + win_s) * sr)
            lead_w = np.concatenate([np.zeros(m, lead.dtype), _window(lead, ia, ib), np.zeros(m, lead.dtype)])
            ea, eb = envelope(lead_w, sr, step), envelope(_window(double, ia - m, ib + m), sr, step)
            n = min(len(ea), len(eb))
            lag, peak, _ = xcorr_lag(ea[:n], eb[:n], max_lag)
            if peak >= min_peak:
                out.append(((ia + ib) / 2 / sr, round(lag * step * 1000, 1)))
            t += hop_s
            if t + win_s > b + 1e-9:
                break
    return out
