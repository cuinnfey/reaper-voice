"""'I heard no speech' from the REAPER toggle: clip diagnostics, debounce, short clips, warm native-rate stream, device by name."""
import json
import time
import wave

import numpy as np
import pytest

from reaper_voice.audio_input.capture import MicError, Recorder, clip_summary, resample, resolve_device
from reaper_voice.audio_input.ptt import PTT
from reaper_voice.config import Settings
from reaper_voice.hud import Hud

DEVICES = [{"name": "iPhone Microphone", "max_input_channels": 1},
           {"name": "MacBook Pro Microphone", "max_input_channels": 1},
           {"name": "MacBook Pro Speakers", "max_input_channels": 0}]


class FakeStream:
    def __init__(self, **kw):
        self.kw, self.started, self.closed = kw, False, False

    def start(self):
        self.started = True

    def stop(self):
        pass

    def close(self):
        self.closed = True

    def feed(self, x):
        for i in range(0, len(x), 480):
            self.kw["callback"](x[i:i + 480, None].astype(np.float32), 480, None, None)


def rec48(streams):
    def factory(**kw):
        streams.append(FakeStream(**kw))
        return streams[-1]
    r = Recorder(16000, 15, "MacBook Pro", stream_factory=factory, devices=DEVICES)
    r.native_sr = 48000
    return r


def tone(sr, s, f=440, amp=0.3):
    t = np.arange(int(sr * s)) / sr
    return amp * np.sin(2 * np.pi * f * t)


# ---- 4. device by name substring
def test_device_by_substring_index_and_default():
    assert resolve_device("macbook pro mic", DEVICES) == (1, "MacBook Pro Microphone")
    assert resolve_device("1", DEVICES) == (1, "MacBook Pro Microphone")
    assert resolve_device("", DEVICES) == (None, None)
    with pytest.raises(MicError, match="iPhone Microphone"):
        resolve_device("Speakers", DEVICES)                     # output-only device is not an input


# ---- 3. warm stream at native rate, resampled to 16 kHz, nothing opened per press
def test_stream_opens_once_at_native_rate_and_is_resampled():
    streams = []
    r = rec48(streams)
    r.open()
    r.open()
    assert len(streams) == 1 and streams[0].started
    assert streams[0].kw["samplerate"] == 48000 and streams[0].kw["device"] == 1
    r.start()
    streams[0].feed(tone(48000, 1.0))
    a = r.stop()
    assert len(streams) == 1                                    # the press did not open a stream
    assert 15800 < len(a) < 16000 + 4900                        # 1 s, plus up to 0.3 s of pre-roll
    assert 0.25 < float(np.max(np.abs(a))) < 0.35               # the tone survived the resample
    assert r.info["device"] == "MacBook Pro Microphone" and r.info["native_sr"] == 48000 and r.info["sr"] == 16000
    assert -12 < r.info["peak_db"] < -9 and r.info["rms_db"] < r.info["peak_db"]
    r.start()
    streams[0].feed(tone(48000, 0.5))
    r.stop()
    assert len(streams) == 1
    r.close()
    assert streams[0].closed


def test_first_words_are_not_cut_by_preroll():
    streams = []
    r = rec48(streams)
    r.open()
    streams[0].feed(tone(48000, 2.0, amp=0.0))                  # 2 s of quiet while ready
    streams[0].feed(tone(48000, 0.3, amp=0.5))                  # speech starts just before the press
    r.start()
    streams[0].feed(tone(48000, 0.2, amp=0.5))
    a = r.stop()
    assert float(np.max(np.abs(a[:1600]))) > 0.3                # the first 0.1 s already has sound
    assert len(a) / 16000 < 0.7                                 # and the pre-roll is bounded


def test_resample_lengths():
    assert len(resample(np.zeros(48000, np.float32), 48000)) == 16000
    x = np.ones(10, np.float32)
    assert resample(x, 16000) is x


def test_open_failure_is_a_mic_error():
    def boom(**kw):
        raise OSError("denied")
    r = Recorder(16000, 15, None, stream_factory=boom)
    with pytest.raises(MicError, match="denied"):
        r.open()


# ---- 2. debounce in the spool trigger
def test_spool_double_fire_is_held_back_then_applied(tmp_path):
    t, calls, ev = [10.0], [0], []
    f = tmp_path / "talk"
    p = PTT(lambda: ev.append(("down", round(t[0], 1))), lambda: ev.append(("up", round(t[0], 1))))

    def sleep(_):
        calls[0] += 1
        if calls[0] == 1:
            f.write_text("1")
        elif calls[0] == 3:
            f.write_text("0")                                   # 0.2 s after "down": inside the 300 ms window
        t[0] += 0.1
        time.sleep(0.002)
    p.add_spool(f, poll_s=0, sleep=sleep, debounce_s=0.3, clock=lambda: t[0])
    time.sleep(0.3)
    p.close()
    assert [e[0] for e in ev] == ["down", "up"]
    assert ev[1][1] - ev[0][1] >= 0.3                           # the up waited out the window


# ---- 1/2. per clip: log, HUD numbers, last_clip.wav, short clip, silence
def cfg_for(tmp_path):
    return Settings(log_dir=str(tmp_path / "logs"))


def info(peak=-90.0, dur=1.1):
    return {"device": "MacBook Pro Microphone", "native_sr": 48000, "sr": 16000, "duration_s": dur,
            "peak_db": peak, "rms_db": peak - 6}


def last(d):
    return json.loads((d / "hud.json").read_text())


def silence_handler(*a):
    return "I heard no speech.", {"path": "silence"}


def test_no_speech_hud_shows_numbers_and_mic_hint(tmp_path):
    from reaper_voice import main as M
    audio = (np.random.default_rng(0).standard_normal(17600) * 3e-5).astype(np.float32)   # quiet noise, not digital zero
    M.process_clip(audio, info(), None, cfg_for(tmp_path), Hud(tmp_path), handle_fn=silence_handler)
    d = last(tmp_path)
    assert d["status"] == "ready"
    assert "heard 1.1 s, peak -90 dB" in d["reply"] and "on MacBook Pro Microphone" in d["reply"]
    assert "Privacy & Security > Microphone" in d["reply"]


def test_no_speech_with_a_healthy_peak_has_no_permission_hint(tmp_path):
    from reaper_voice import main as M
    M.process_clip(tone(16000, 1.0, amp=0.1).astype(np.float32), info(peak=-20), None, cfg_for(tmp_path),
                   Hud(tmp_path), handle_fn=silence_handler)
    assert "Privacy" not in last(tmp_path)["reply"] and "peak -20 dB" in last(tmp_path)["reply"]


def test_digital_silence_is_caught_in_the_spool_path(tmp_path):
    from reaper_voice import main as M
    called = []
    M.process_clip(np.zeros(17600, np.float32), info(peak=-120), None, cfg_for(tmp_path), Hud(tmp_path),
                   handle_fn=lambda *a: called.append(1))
    d = last(tmp_path)
    assert d["status"] == "error" and "Microphone" in d["reply"] and "peak -120 dB" in d["reply"] and not called


def test_last_clip_saved_and_overwritten(tmp_path):
    from reaper_voice import main as M
    cfg = cfg_for(tmp_path)
    for n in (16000, 8000):
        M.process_clip(tone(16000, n / 16000).astype(np.float32), info(), None, cfg, Hud(tmp_path),
                       handle_fn=lambda *a: ("ok", {"path": "fast"}))
    with wave.open(str(tmp_path / "logs" / "last_clip.wav")) as w:
        assert w.getframerate() == 16000 and w.getnframes() == 8000


def test_short_clip_skips_vad(tmp_path):
    from reaper_voice import main as M
    called = []
    M.process_clip(np.zeros(1600, np.float32), info(dur=0.1), None, cfg_for(tmp_path), Hud(tmp_path),
                   handle_fn=lambda *a: called.append(1))
    d = last(tmp_path)
    assert not called and d["status"] == "ready" and "Too short" in d["reply"]


def test_clip_summary_text():
    assert clip_summary(info()) == "heard 1.1 s, peak -90 dB, rms -96 dB on MacBook Pro Microphone"
