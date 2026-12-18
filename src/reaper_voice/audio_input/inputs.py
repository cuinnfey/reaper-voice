"""Input devices: names of their channels (CoreAudio) and the --list-inputs report with a live meter per channel.
Read-only. The meter opens each device once for a few seconds; nothing is written anywhere."""
from __future__ import annotations

import ctypes
import ctypes.util
import struct
import sys
import time

import numpy as np

from .capture import is_phone, to_db


def _fourcc(s: str) -> int:
    return struct.unpack(">I", s.encode())[0]


def channel_names(device_name: str, max_channels: int = 256) -> list[str]:
    """Channel labels of an input device as CoreAudio reports them (the Apollo gives 'MIC/LINE/HIZ 1', 'TALKBACK 1', ...).
    [] when they cannot be read (not macOS, device not found). Never raises."""
    if sys.platform != "darwin":
        return []
    try:
        ca = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreAudio"))
        cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))

        class Addr(ctypes.Structure):
            _fields_ = [("sel", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("el", ctypes.c_uint32)]

        ca.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, ctypes.POINTER(Addr), ctypes.c_uint32, ctypes.c_void_p,
                                                  ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        ca.AudioObjectGetPropertyDataSize.argtypes = [ctypes.c_uint32, ctypes.POINTER(Addr), ctypes.c_uint32, ctypes.c_void_p,
                                                      ctypes.POINTER(ctypes.c_uint32)]
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [ctypes.c_void_p]

        def get_str(obj, sel, scope, el):
            a, ref, sz = Addr(_fourcc(sel), _fourcc(scope), el), ctypes.c_void_p(), ctypes.c_uint32(8)
            if ca.AudioObjectGetPropertyData(obj, ctypes.byref(a), 0, None, ctypes.byref(sz), ctypes.byref(ref)) or not ref.value:
                return ""
            buf = ctypes.create_string_buffer(256)
            ok = cf.CFStringGetCString(ref.value, buf, 256, 0x08000100)   # UTF-8
            cf.CFRelease(ref.value)
            return buf.value.decode("utf-8", "replace") if ok else ""

        a, sz = Addr(_fourcc("dev#"), _fourcc("glob"), 0), ctypes.c_uint32()
        ca.AudioObjectGetPropertyDataSize(1, ctypes.byref(a), 0, None, ctypes.byref(sz))
        ids = (ctypes.c_uint32 * (sz.value // 4))()
        ca.AudioObjectGetPropertyData(1, ctypes.byref(a), 0, None, ctypes.byref(sz), ids)
        for dev in ids:
            if get_str(dev, "lnam", "glob", 0) == device_name:
                return [get_str(dev, "lchn", "inpt", c) for c in range(1, max_channels + 1)][:max_channels]
    except Exception:  # noqa: BLE001  (labels are a nicety)
        return []
    return []


def find_channel(names: list[str], word: str) -> int:
    """1-based number of the first channel whose label contains word (case-insensitive). 0 when none."""
    for i, n in enumerate(names):
        if word.lower() in n.lower():
            return i + 1
    return 0


def meter(device: int, channels: int, rate: int, seconds: float, stream_factory=None, clock=time.monotonic,
          sleep=time.sleep) -> list[float]:
    """Open `device` once and return the peak of every channel in dBFS over `seconds`."""
    peaks = np.zeros(channels, np.float32)

    def cb(indata, frames, time_info, status):
        np.maximum(peaks, np.abs(indata).max(axis=0), out=peaks)

    if stream_factory is None:
        import sounddevice as sd
        stream_factory = sd.InputStream
    with stream_factory(samplerate=rate, channels=channels, dtype="float32", device=device, callback=cb):
        end = clock() + seconds
        while clock() < end:
            sleep(0.05)
    return [to_db(float(p)) for p in peaks]


def list_inputs(seconds: float = 5.0, devices=None, names_fn=channel_names, meter_fn=meter, out=print,
                include_phone: bool = False) -> int:
    """Print every input device with its channel count and rate, then a peak meter per channel for `seconds`."""
    if devices is None:
        import sounddevice as sd
        devices = sd.query_devices()
        default_in = sd.default.device[0]
    else:
        default_in = None
    ins = [(i, d) for i, d in enumerate(devices) if d["max_input_channels"] > 0]
    skipped = [d["name"] for _, d in ins if is_phone(d["name"])] if not include_phone else []
    ins = [(i, d) for i, d in ins if d["name"] not in skipped]          # opening a phone mic turns the phone's mic indicator on
    if skipped:
        out(f"Skipped (opening it wakes the phone's microphone): {', '.join(skipped)}. Use --include-phone to meter it.")
    if not ins:
        out("No input devices found.")
        return 1
    out("Input devices (use a part of the name as input_device):")
    for i, d in ins:
        mark = "  (default)" if i == default_in else ""
        out(f"  [{i}] {d['name']}: {d['max_input_channels']} ch, {int(d['default_samplerate'])} Hz{mark}")
    out(f"\nMeter: {seconds:g} s per device. Talk or play now. Channels at -120 dB are silent.")
    for i, d in ins:
        n, rate = d["max_input_channels"], int(d["default_samplerate"])
        try:
            peaks = meter_fn(i, n, rate, seconds)
        except Exception as e:  # noqa: BLE001
            out(f"\n[{i}] {d['name']}: cannot open ({e}). Check System Settings > Privacy & Security > Microphone.")
            continue
        labels = names_fn(d["name"], n)
        out(f"\n[{i}] {d['name']} ({n} ch, {rate} Hz). input_device = {d['name']!r}")
        for c, p in enumerate(peaks, 1):
            lab = labels[c - 1] if c - 1 < len(labels) and not labels[c - 1].isdigit() else ""
            bar = "#" * max(0, int((p + 80) / 4)) if p > -80 else ""
            out(f"  ch {c:>2}  {p:>6.1f} dB  {bar:<20} {lab}")
    return 0
