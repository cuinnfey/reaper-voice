"""Multi-channel interfaces (Apollo) and the TALK button as push-to-talk. Fake streams, no hardware."""
import numpy as np
import pytest

from reaper_voice.audio_input.capture import MicError, Recorder, resample
from reaper_voice.audio_input.inputs import find_channel, list_inputs
from reaper_voice.audio_input.talkback import TalkbackGate, find_talkback

APOLLO = {"name": "Universal Audio Thunderbolt", "max_input_channels": 28, "default_samplerate": 96000.0}
DEVICES = [{"name": "MacBook Pro Microphone", "max_input_channels": 1, "default_samplerate": 48000.0},
           {"name": "Speakers", "max_input_channels": 0, "default_samplerate": 48000.0}, APOLLO]
LABELS = [f"IN {i}" for i in range(1, 27)] + ["TALKBACK 1", "TALKBACK 2"]


class Stream:
    def __init__(self, **kw):
        self.kw = kw

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass

    def feed(self, block):                      # block: (frames, channels)
        self.kw["callback"](block.astype(np.float32), len(block), None, None)


def rec_with(streams, **kw):
    def factory(**k):
        streams.append(Stream(**k))
        return streams[-1]
    return Recorder(16000, 15, "Universal", stream_factory=factory, devices=DEVICES, **kw)


def test_single_channel_is_picked_from_many():
    s = []
    r = rec_with(s, channel=3)
    r.native_sr = 96000
    r.open()
    assert s[0].kw["channels"] == 3                       # fake path opens channels 1..3, uses the third
    block = np.zeros((9600, 3))
    block[:, 2] = 0.5
    s[0].feed(block)
    r.start()
    s[0].feed(block)
    assert abs(r.stop().max() - 0.5) < 0.05


def test_stereo_pair_is_averaged_to_mono():
    s = []
    r = rec_with(s, channel=2, channels=2)
    r.open()
    block = np.zeros((4800, 3))
    block[:, 1], block[:, 2] = 0.2, 0.6
    r.start()
    s[0].feed(block)
    assert abs(r.stop().mean() - 0.4) < 0.05


def test_tap_gets_every_mono_block():
    seen = []
    s = []
    r = rec_with(s, channel=1, tap=lambda x: seen.append(len(x)))
    r.open()
    s[0].feed(np.zeros((480, 1)))
    assert seen == [480]


def test_open_error_names_device_and_channel():
    def boom(**kw):
        raise OSError("denied")
    r = Recorder(16000, 15, "Universal", stream_factory=boom, devices=DEVICES, channel=27, channels=2)
    with pytest.raises(MicError, match=r"Universal Audio Thunderbolt.*channel 27-28.*denied"):
        r.open()


@pytest.mark.parametrize("sr", [44100, 48000, 88200, 96000, 192000])
def test_every_rate_resamples_to_16k(sr):
    x = np.sin(2 * np.pi * 440 * np.arange(sr) / sr).astype(np.float32)
    y = resample(x, sr, 16000)
    assert abs(len(y) - 16000) <= 1


# ---- talkback gate
def run_gate(levels, block_s=0.05, **kw):
    ev = []
    g = TalkbackGate(lambda: ev.append("down"), lambda: ev.append("up"), **kw)
    for db in levels:
        amp = 0.0 if db is None else 10 ** (db / 20)
        g.feed(np.full(int(48000 * block_s), amp, np.float32), 48000)
    return ev, g


def test_gate_down_after_attack_and_up_after_release():
    ev, _ = run_gate([None] * 10 + [-30] * 10 + [-30] * 2 + [None] * 10 + [None] * 4)
    assert ev == ["down", "up"]


def test_gate_ignores_a_blip_shorter_than_attack():
    ev, _ = run_gate([None] * 5 + [-30] * 2 + [None] * 30)       # 100 ms
    assert ev == []


def test_gate_bridges_a_pause_shorter_than_release():
    ev, _ = run_gate([-30] * 6 + [None] * 8 + [-30] * 6 + [None] * 20)   # 400 ms pause
    assert ev == ["down", "up"]


def test_gate_latched_noisy_room_still_releases():
    # room at -45 dB (above open_db -50 once the floor is learned it must not count as speech)
    ev, g = run_gate([-45] * 40 + [-20] * 10 + [-45] * 20, open_db=-60)
    assert ev == ["down", "up"] and g.floor_db < -40


# ---- finding the talkback channel
def test_find_talkback_by_label():
    names = lambda name, n: LABELS
    assert find_talkback("", 0, DEVICES, names) == ("Universal Audio Thunderbolt", 27)
    assert find_talkback("universal", 0, DEVICES, names)[1] == 27
    assert find_talkback("universal", 28, DEVICES, names)[1] == 28
    assert find_channel(LABELS, "talkback") == 27


def test_find_talkback_errors_name_the_device():
    with pytest.raises(MicError, match="TALKBACK.*Universal Audio Thunderbolt"):
        find_talkback("universal", 0, DEVICES, lambda name, n: ["IN 1"])
    with pytest.raises(MicError, match="talkback_channel = 40"):
        find_talkback("universal", 40, DEVICES, lambda name, n: LABELS)


# ---- --list-inputs
def test_list_inputs_prints_devices_and_meters():
    out = []
    peaks = lambda i, n, rate, sec: [-120.0] * (n - 2) + [-12.0, -120.0]
    rc = list_inputs(5, DEVICES, lambda name, n: LABELS, peaks, out.append)
    text = "\n".join(out)
    assert rc == 0
    assert "28 ch, 96000 Hz" in text and "MacBook Pro Microphone" in text and "Speakers" not in text
    assert "ch 27   -12.0 dB" in text and "TALKBACK 1" in text


def test_list_inputs_reports_unopenable_device():
    out = []

    def boom(*a):
        raise OSError("busy")
    list_inputs(1, DEVICES, lambda *a: [], boom, out.append)
    assert any("cannot open (busy)" in line for line in out)
