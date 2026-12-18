"""Mic capture. One warm input stream opened at the device's native rate (the MacBook mic is 48 kHz), kept open while the
loop runs. start() / stop() only switch recording on and off, so the first words are not cut and nothing is opened per press.
stop() returns 16 kHz mono float32 and fills self.info (device, rates, duration, peak and RMS in dBFS)."""
from __future__ import annotations

import collections
import math
import threading

import numpy as np

SAMPLE_RATE = 16000
PREROLL_S = 0.3        # audio kept from before start(): the stream is warm, so a press never cuts the first word
FLOOR_DB = -120.0


class MicError(RuntimeError):
    pass


def resolve_device(spec, devices=None):
    """spec: "" / None = system default. A number = device index. Text = case-insensitive substring of an input device name.
    Returns (device index or None, name or None). Raises MicError listing the input devices when nothing matches."""
    if spec in ("", None):
        return None, None
    if devices is None:
        import sounddevice as sd
        devices = sd.query_devices()
    inputs = [(i, d) for i, d in enumerate(devices) if d["max_input_channels"] > 0]
    if isinstance(spec, int) or str(spec).strip().isdigit():
        for i, d in inputs:
            if i == int(spec):
                return i, d["name"]
    else:
        for i, d in inputs:
            if str(spec).strip().lower() in d["name"].lower():
                return i, d["name"]
    names = ", ".join(f"{d['name']!r}" for _, d in inputs) or "none"
    raise MicError(f"no input device matches {spec!r}. Input devices: {names}")


def to_db(x: float) -> float:
    return FLOOR_DB if x <= 1e-6 else max(FLOOR_DB, round(20 * math.log10(x), 1))


def resample(audio: np.ndarray, src: int, dst: int = SAMPLE_RATE) -> np.ndarray:
    if src == dst or len(audio) == 0:
        return audio
    try:
        from scipy.signal import resample_poly
        g = math.gcd(src, dst)
        return resample_poly(audio, dst // g, src // g).astype(np.float32)
    except ImportError:   # shortcut: linear interpolation without a low-pass filter. Install scipy (audio extra) to avoid it.
        n = int(round(len(audio) * dst / src))
        return np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)


def clip_summary(info: dict) -> str:
    return (f"heard {info['duration_s']:.1f} s, peak {info['peak_db']:.0f} dB, rms {info['rms_db']:.0f} dB "
            f"on {info['device']}")


class Recorder:
    def __init__(self, sample_rate: int = SAMPLE_RATE, max_s: float = 15.0, device=None, stream_factory=None,
                 devices=None):
        self.sr, self.max_s, self.spec = sample_rate, max_s, device
        self._factory, self._devices = stream_factory, devices
        self._lock = threading.Lock()
        self._stream = None
        self._recording = False
        self._chunks: list[np.ndarray] = []
        self._n = 0
        self._pre: collections.deque = collections.deque()
        self._pre_n = 0
        self.native_sr = sample_rate
        self.device_name = "default input"
        self.info: dict = {}

    def _callback(self, indata, frames, time_info, status):
        x = indata[:, 0].copy()
        with self._lock:
            if self._recording:
                if self._n < self.max_s * self.native_sr:
                    self._chunks.append(x)
                    self._n += len(x)
                return
            self._pre.append(x)
            self._pre_n += len(x)
            while self._pre_n - len(self._pre[0]) >= PREROLL_S * self.native_sr:
                self._pre_n -= len(self._pre.popleft())

    def open(self) -> None:
        """Open the warm stream. Safe to call twice."""
        if self._stream is not None:
            return
        try:
            index, name = resolve_device(self.spec, self._devices)
            factory = self._factory
            if factory is None:
                import sounddevice as sd
                factory = sd.InputStream
                dev = sd.query_devices(index, "input")
                self.native_sr = int(dev["default_samplerate"])
                name = name or dev["name"]
            self.device_name = name or "default input"
            self._pre.clear()
            self._pre_n = 0
            self._stream = factory(samplerate=self.native_sr, channels=1, dtype="float32", device=index,
                                   callback=self._callback)
            self._stream.start()
        except MicError:
            self._stream = None
            raise
        except Exception as e:  # PortAudioError, no mic permission, no device
            self._stream = None
            raise MicError(f"cannot open microphone: {e}") from e

    def start(self) -> None:
        self.open()                          # normally already open; this only matters if the warm open failed
        with self._lock:
            self._chunks = list(self._pre)
            self._n = self._pre_n
            self._pre.clear()
            self._pre_n = 0
            self._recording = True

    def stop(self) -> np.ndarray:
        with self._lock:
            self._recording = False
            raw = np.concatenate(self._chunks) if self._chunks else np.zeros(0, np.float32)
            self._chunks, self._n = [], 0
        raw = raw[: int(self.max_s * self.native_sr)]
        audio = resample(raw.astype(np.float32, copy=False), self.native_sr, self.sr)
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        rms = float(np.sqrt(np.mean(audio ** 2))) if len(audio) else 0.0
        self.info = {"device": self.device_name, "native_sr": self.native_sr, "sr": self.sr,
                     "duration_s": round(len(audio) / self.sr, 2), "peak_db": to_db(peak), "rms_db": to_db(rms)}
        return audio

    def close(self) -> None:
        s, self._stream = self._stream, None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:
                pass
