"""Mic capture. One warm input stream opened at the device's native rate (the MacBook mic is 48 kHz), kept open while the
loop runs. start() / stop() only switch recording on and off, so the first words are not cut and nothing is opened per press.
stop() returns 16 kHz mono float32 and fills self.info (device, rates, duration, peak and RMS in dBFS)."""
from __future__ import annotations

import collections
import math
import sys
import threading
import time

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


def is_phone(name: str | None) -> bool:
    """A Continuity phone / tablet microphone. Opening it makes the phone show "microphone on", so it is never opened unless
    the user names it (input_device or --include-phone)."""
    n = (name or "").lower()
    return "iphone" in n or "ipad" in n or "continuity" in n


def default_input(devices, default_index=None) -> int | None:
    """The macOS default input, unless that is a phone: then the first built-in / other input that is not one."""
    ok = lambda i: 0 <= i < len(devices) and devices[i]["max_input_channels"] > 0 and not is_phone(devices[i]["name"])  # noqa: E731
    if default_index is not None and ok(default_index):
        return default_index
    return next((i for i in range(len(devices)) if ok(i)), None)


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
                 devices=None, channel: int = 0, channels: int = 1, tap=None, meter: bool = False):
        """channel: 1-based first input channel (0 = channel 1). channels: 1 = that channel, 2 = a pair, averaged to mono.
        tap: optional function called with every mono block (native rate) from the audio callback; keep it fast.
        meter: open every channel of the device and keep a peak per channel (take_peaks); for the HUD channel picker.
        Off by default: only the wanted channels are opened."""
        self.sr, self.max_s, self.spec = sample_rate, max_s, device
        self.channel, self.n_channels, self.tap = max(int(channel or 1), 1), max(int(channels or 1), 1), tap
        self._factory, self._devices = stream_factory, devices
        self._lock = threading.Lock()
        self._open_lock = threading.RLock()              # open / close / reconfigure: the HUD thread and a key press can meet
        self.meter = meter
        self._pk = None
        self._stream = None
        self._recording = False
        self._chunks: list[np.ndarray] = []
        self._n = 0
        self._pre: collections.deque = collections.deque()
        self._pre_n = 0
        self.native_sr = sample_rate
        self.device_name = "default input"
        self._cols = None
        self.info: dict = {}
        self.blocks = 0                                  # blocks the driver delivered since the stream opened
        self.nonzero_blocks = 0                          # of those, blocks with any sample that is not exactly 0.0
        self.opened_at = 0.0

    def _callback(self, indata, frames, time_info, status):
        if self.meter:
            pk = np.abs(indata).max(axis=0)
            self._pk = pk if self._pk is None or len(self._pk) != len(pk) else np.maximum(self._pk, pk)
        x = (indata[:, self._cols] if self._cols is not None else indata[:, :1])
        x = (x[:, 0] if x.shape[1] == 1 else x.mean(axis=1)).astype(np.float32, copy=True)
        self.blocks += 1
        if x.any():
            self.nonzero_blocks += 1
        if self.tap is not None:
            self.tap(x)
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
        with self._open_lock:
            self._open()

    def _open(self) -> None:
        if self._stream is not None:
            return
        try:
            index, name = resolve_device(self.spec, self._devices)
            factory = self._factory
            max_ch = None
            if factory is None:
                import sounddevice as sd
                factory = sd.InputStream
                if index is None:                                 # never the phone, even when macOS made it the default
                    index = default_input(sd.query_devices(), sd.default.device[0])
                dev = sd.query_devices(index, "input")
                self.native_sr = int(dev["default_samplerate"])   # the device's own rate: never ask it to change (REAPER may hold it)
                name = name or dev["name"]
                max_ch = int(dev["max_input_channels"])
            self.device_name = name or "default input"
            first, n = self.channel, self.n_channels
            if max_ch is not None and first + n - 1 > max_ch:
                raise MicError(f"{self.device_name!r} has {max_ch} input channel(s), but input_channel = {first}"
                               + (f" and input_channels = {n}" if n > 1 else "") + ". Run: reaper-voice --list-inputs")
            kw = {}
            all_ch = max_ch or (self._devices[index]["max_input_channels"] if self.meter and index is not None and self._devices else None)
            if self.meter and all_ch:
                # every channel, so each can be metered; the wanted ones are picked from the block
                open_ch, self._cols = all_ch, slice(first - 1, first - 1 + n)
            elif max_ch is None:
                open_ch, self._cols = first - 1 + n, slice(first - 1, first - 1 + n)
            elif sys.platform == "darwin":
                # open only the wanted channels of a many-channel device (CoreAudio channel map)
                kw["extra_settings"] = sd.CoreAudioSettings(channel_map=list(range(first - 1, first - 1 + n)))
                open_ch, self._cols = n, slice(0, n)
            else:
                open_ch, self._cols = first - 1 + n, slice(first - 1, first - 1 + n)
            self._pre.clear()
            self._pre_n = 0
            self._pk = None
            self.blocks = self.nonzero_blocks = 0
            self.opened_at = time.monotonic()
            self._stream = factory(samplerate=self.native_sr, channels=open_ch, dtype="float32", device=index,
                                   callback=self._callback, **kw)
            self._stream.start()
        except MicError:
            self._stream = None
            raise
        except Exception as e:  # PortAudioError, no mic permission, no device
            self._stream = None
            raise MicError(f"cannot open microphone {self.device_name!r} channel {self.channel}"
                           + (f"-{self.channel + self.n_channels - 1}" if self.n_channels > 1 else "") + f": {e}") from e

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
                     "duration_s": round(len(audio) / self.sr, 2), "peak_db": to_db(peak), "rms_db": to_db(rms),
                     "digital_zero": bool(len(raw)) and not raw.any()}      # exact 0.0 samples: the driver sent nothing
        return audio

    def close(self) -> None:
        with self._open_lock:
            s, self._stream = self._stream, None
            if s is not None:
                try:
                    s.stop()
                    s.close()
                except Exception:
                    pass

    @property
    def recording(self) -> bool:
        return self._recording

    def reconfigure(self, **kw) -> None:
        """Close the stream, change device / channel / channels / tap / meter, open again. Never while recording."""
        with self._open_lock:
            self.close()
            for k, v in kw.items():
                setattr(self, {"device": "spec", "channels": "n_channels"}.get(k, k), v)
            self.channel, self.n_channels = max(int(self.channel or 1), 1), max(int(self.n_channels or 1), 1)
            self._open()

    def take_peaks(self) -> list[float] | None:
        """Peak of every channel (dBFS) since the last call; None when not metering or nothing arrived yet."""
        pk, self._pk = self._pk, None
        return None if pk is None else [to_db(float(v)) for v in pk]
