"""Phase 3: capture, VAD, PTT, vocab prompt, audio -> route wiring. No mic needed."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from reaper_voice.agent.tools import Toolbox
from reaper_voice.audio_input.capture import MicError, Recorder
from reaper_voice.audio_input.ptt import PTT
from reaper_voice.config import Settings
from reaper_voice.main import handle_audio, read_wav
from reaper_voice.reaper_bridge.mock import MockReaperClient
from reaper_voice.stt.vocab import build_prompt

AUDIO = Path(__file__).parent / "fixtures" / "audio"


class FakeStream:
    def __init__(self, callback, **kw):
        self.cb = callback

    def start(self):
        for _ in range(3):
            self.cb(np.full((1600, 1), 0.1, np.float32), 1600, None, None)

    def stop(self): ...
    def close(self): ...


def test_recorder_collects_mono_float32():
    r = Recorder(stream_factory=lambda **kw: FakeStream(kw["callback"]))
    r.start()
    a = r.stop()
    assert a.dtype == np.float32 and a.shape == (4800,)


def test_recorder_caps_length():
    r = Recorder(max_s=0.2, stream_factory=lambda **kw: FakeStream(kw["callback"]))
    r.start()
    assert len(r.stop()) == 3200  # stops after the cap is reached


def test_recorder_mic_error():
    def boom(**kw):
        raise OSError("denied")
    with pytest.raises(MicError):
        Recorder(stream_factory=boom).start()


def test_ptt_or_of_sources():
    ev = []
    p = PTT(lambda: ev.append("on"), lambda: ev.append("off"))
    p.down("key"); p.down("midi"); p.up("key")
    assert ev == ["on"]
    p.up("midi"); p.up("midi")
    assert ev == ["on", "off"]


def test_ptt_midi_note_and_cc():
    ev = []
    p = PTT(lambda: ev.append("on"), lambda: ev.append("off"))
    m = SimpleNamespace
    p.handle_midi(m(type="note_on", note=60, velocity=100), 60, None)
    p.handle_midi(m(type="note_on", note=61, velocity=100), 60, None)  # other note ignored
    p.handle_midi(m(type="note_on", note=60, velocity=0), 60, None)    # velocity 0 = off
    p.handle_midi(m(type="control_change", control=64, value=127), None, 64)
    p.handle_midi(m(type="control_change", control=64, value=0), None, 64)
    assert ev == ["on", "off", "on", "off"]


def test_vocab_prompt_has_names_once_and_is_capped():
    p = build_prompt(MockReaperClient().get_state())
    assert "Snare Top" in p and p.count("Snare Top") == 1
    big = {"tracks": [{"name": f"Track number {i}", "fx": []} for i in range(200)]}
    assert len(build_prompt(big)) <= 600
    assert build_prompt(None) == ""


def test_vad_silence_is_empty_and_speech_is_trimmed():
    from reaper_voice.audio_input.vad import trim
    assert len(trim(np.zeros(16000, np.float32))) == 0
    speech = read_wav(str(AUDIO / "mute_kick.wav"))
    padded = np.concatenate([np.zeros(24000, np.float32), speech, np.zeros(24000, np.float32)])
    out = trim(padded)
    assert 0.5 * len(speech) < len(out) < len(padded) - 24000


def _box():
    return Toolbox(MockReaperClient(), Settings())


def test_handle_audio_routes_and_times():
    cfg = Settings()
    seen = {}

    def fake(clip, prompt):
        seen["prompt"] = prompt
        return "solo the overheads"
    reply, rec = handle_audio(np.ones(16000, np.float32) * 0.1, _box(), cfg,
                              transcribe_fn=fake, trim_fn=lambda a: a)
    assert "OH L" in reply and "Snare Top" in seen["prompt"]
    assert {"vad_ms", "stt_ms", "route_ms", "reaper_ms", "total_ms"} <= rec.keys()


def test_handle_audio_silence_skips_stt():
    def no(*a):
        raise AssertionError("stt must not run")
    reply, rec = handle_audio(np.zeros(16000, np.float32), _box(), Settings(), transcribe_fn=no,
                              trim_fn=lambda a: a[:0])
    assert reply == "I heard no speech." and rec["path"] == "silence"


def _model_cached(name: str) -> bool:
    return (Path.home() / ".cache/huggingface/hub" / ("models--" + name.replace("/", "--"))).exists()


@pytest.mark.stt
@pytest.mark.parametrize("wav,expect", [("play", "play"), ("mute_kick", "mute the kick"),
                                        ("vol", "snare top"), ("solo", "overheads")])
def test_real_whisper_on_say_fixtures(wav, expect):
    cfg = Settings()
    if not _model_cached(cfg.whisper_model):
        pytest.skip(f"{cfg.whisper_model} not downloaded")
    pytest.importorskip("mlx_whisper")
    reply, rec = handle_audio(read_wav(str(AUDIO / f"{wav}.wav")), _box(), cfg)
    assert expect in rec["text"].lower()
    assert rec["stt_ms"] < 3000


def test_right_option_maps_to_alt_r():
    from pynput import keyboard
    from reaper_voice.audio_input.ptt import resolve_key
    assert resolve_key("right_option") is keyboard.Key.alt_r
    assert resolve_key("f13") is keyboard.Key.f13
    assert resolve_key("x") == keyboard.KeyCode.from_char("x")
    with pytest.raises(ValueError):
        resolve_key("no_such_key")


def test_enter_mode_toggles_with_fake_stdin():
    import io
    import time
    ev = []
    p = PTT(lambda: ev.append("down"), lambda: ev.append("up"))
    p._enter_loop(io.StringIO("\n\n\n\n"))
    assert ev == ["down", "up", "down", "up"]


def test_untrusted_keys_fall_back_to_enter():
    from reaper_voice.main import choose_ptt
    mode, msg = choose_ptt("key", (False, "add Terminal"))
    assert mode == "enter" and "add Terminal" in msg
    assert choose_ptt("key", (True, ""))[0] == "key"
    assert choose_ptt("enter", (False, "x"))[0] == "enter"
