"""The voice input follows REAPER's audio device, and the HUD channel picker. Fake bridge, fake streams, no hardware."""
import json
import time
from types import SimpleNamespace

import numpy as np
import pytest

from reaper_voice import ollama_runtime as rt
from reaper_voice.audio_input import follow
from reaper_voice.audio_input.capture import MicError, Recorder
from reaper_voice.audio_input.control import InputControl
from reaper_voice.audio_input.talkback import TalkbackGate
from reaper_voice.config import save_user_values

APOLLO = {"name": "Universal Audio Thunderbolt", "max_input_channels": 28, "default_samplerate": 48000.0}
MAC = {"name": "MacBook Pro Microphone", "max_input_channels": 1, "default_samplerate": 48000.0}
DEVICES = [MAC, {"name": "Speakers", "max_input_channels": 0, "default_samplerate": 48000.0}, APOLLO]
LABELS = [f"MIC/LINE {i}" for i in range(1, 27)] + ["TALKBACK 1", "TALKBACK 2"]


# ---- where REAPER's device name comes from -------------------------------------------------------------------
class Bridge:
    def __init__(self, name="Universal Audio Thunderbolt", ok=True):
        self.name, self.ok, self.dir = name, ok, None

    def call(self, op, args):
        assert op == "audio_device"
        if not self.ok:
            raise ConnectionError("bridge down")
        return {"ok": True, "result": {"input": self.name, "output": self.name, "srate": 48000, "bsize": 512, "open": True}}


def ini(tmp_path, text):
    res = tmp_path / "res"
    (res / "Scripts" / "reaper_voice_spool").mkdir(parents=True, exist_ok=True)
    (res / "reaper.ini").write_text(text)
    return res / "Scripts" / "reaper_voice_spool"


def test_device_comes_from_the_bridge_first(tmp_path):
    spool = ini(tmp_path, "[REAPER]\ncoreaudioindevnew=Old Device\n")
    assert follow.reaper_device(Bridge(), spool) == {"name": "Universal Audio Thunderbolt", "srate": 48000, "source": "reaper"}


def test_bridge_down_reads_reaper_ini_only_in_the_reaper_section(tmp_path, monkeypatch):
    monkeypatch.delenv("REAPER_RESOURCE_PATH", raising=False)
    monkeypatch.setattr(follow, "INI_KEY", "coreaudioindevnew")
    spool = ini(tmp_path, "[other]\ncoreaudioindevnew=Wrong\n[REAPER]\nx=1\ncoreaudioindevnew=Universal Audio Thunderbolt\n")
    before = (spool.parents[1] / "reaper.ini").read_text()
    d = follow.reaper_device(Bridge(ok=False), spool)
    assert (d["name"], d["source"]) == ("Universal Audio Thunderbolt", "ini")
    assert (spool.parents[1] / "reaper.ini").read_text() == before            # read only


def test_nothing_known_gives_none(tmp_path):
    assert follow.reaper_device(None, tmp_path / "a" / "b" / "c")["source"] == "none"


@pytest.mark.parametrize("reaper, want", [("Universal Audio Thunderbolt", 2), ("universal audio thunderbolt", 2),
                                          ("Universal Audio", 2), ("MacBook Pro Microphone (Built-in)", 0),
                                          ("Speakers", None), ("Nope", None), (None, None)])
def test_reaper_name_maps_to_the_coreaudio_input(reaper, want):
    m = follow.match_device(reaper, DEVICES)
    assert (m[0] if m else None) == want


def test_pick_input_follow_default_and_override():
    info = {"name": "Universal Audio Thunderbolt", "source": "reaper"}
    assert follow.pick_input("", info, DEVICES)[0] == 2
    assert follow.pick_input("reaper", info, DEVICES)[0] == 2
    assert follow.pick_input("default", info, DEVICES)[0] is None
    assert follow.pick_input("MacBook", info, DEVICES)[0] == "MacBook"        # explicit override wins over REAPER
    assert follow.pick_input("", {"name": "Dante", "source": "reaper"}, DEVICES)[0] is None   # not an input here: default
    with pytest.raises(MicError):
        follow.pick_input("Nothing Like It", info, DEVICES)


def test_watcher_reads_every_period():
    seen = []
    w = follow.DeviceWatcher(lambda: "client", None, 0.01, reader=lambda c, s: seen.append(c) or {"name": "X"})
    w.start()
    time.sleep(0.15)
    w.close()
    assert w.info == {"name": "X"} and len(seen) >= 3


# ---- the stream follows it, and the HUD picks channels -------------------------------------------------------
class Stream:
    def __init__(self, **kw):
        self.kw, self.closed = kw, False

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        self.closed = True

    def feed(self, block):
        self.kw["callback"](block.astype(np.float32), len(block), None, None)


class Rig:
    def __init__(self, tmp_path, device="Universal Audio Thunderbolt", **cfg):
        self.streams, self.saved = [], []
        self.spool = tmp_path / "spool"
        self.spool.mkdir()
        self.cfg = SimpleNamespace(input_device="", input_channel=1, input_channels=1, talk_button=False, talkback_channel=0,
                                   talkback_attack_ms=50, talkback_release_ms=100, talkback_open_db=-50.0, **cfg)
        self.watcher = SimpleNamespace(info={"name": device, "srate": 48000, "source": "reaper"})
        self.rec = Recorder(16000, 15, None, stream_factory=self._factory, devices=DEVICES)
        self.downs = []
        self.gate = TalkbackGate(lambda: self.downs.append("down"), lambda: self.downs.append("up"), 0.05, 0.1)
        self.ctl = InputControl(self.cfg, self.rec, self.spool, self.watcher, self.gate, None, devices_fn=lambda: DEVICES,
                                names_fn=lambda n, k: LABELS if "Universal" in n else [], save_fn=self.saved.append)

    def _factory(self, **kw):
        self.streams.append(Stream(**kw))
        return self.streams[-1]

    def choose(self, **d):
        (self.spool / "voice_input.json").write_text(json.dumps(d))
        (self.spool / "voice_input.json").touch()
        import os
        st = (self.spool / "voice_input.json").stat()
        os.utime(self.spool / "voice_input.json", ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))   # a new mtime, whatever the clock
        self.ctl.tick()

    def levels(self):
        text = (self.spool / "voice_levels.txt").read_text()
        kv = dict(l.split("=", 1) for l in text.splitlines() if "=" in l and not l.startswith("ch\t"))
        chans = [l.split("\t") for l in text.splitlines() if l.startswith("ch\t")]
        return kv, chans


def test_opens_the_device_reaper_uses(tmp_path):
    r = Rig(tmp_path)
    assert r.ctl.apply() is True
    assert r.rec.device_name == "Universal Audio Thunderbolt"
    assert r.streams[0].kw["channels"] == 28 or r.streams[0].kw["channels"] == 1       # one stream, on the Apollo


def test_reaper_changes_device_and_the_stream_reopens_on_the_next_tick(tmp_path):
    r = Rig(tmp_path)
    r.ctl.apply()
    first = r.streams[0]
    r.watcher.info = {"name": "MacBook Pro Microphone", "srate": 48000, "source": "reaper"}
    r.ctl.tick()
    assert first.closed and len(r.streams) == 2
    assert r.rec.device_name == "MacBook Pro Microphone"
    r.ctl.tick()
    assert len(r.streams) == 2                                                         # nothing changed: not reopened again


def test_channel_out_of_range_on_the_new_device_falls_back_to_channel_1(tmp_path):
    r = Rig(tmp_path)
    r.ctl.state["channel"] = 27
    r.ctl.apply()
    assert r.rec.channel == 27
    r.watcher.info = {"name": "MacBook Pro Microphone", "srate": 48000, "source": "reaper"}
    r.ctl.tick()
    assert r.rec.channel == 1 and "1 input channel" in r.ctl.note


def test_explicit_input_device_is_an_override(tmp_path):
    r = Rig(tmp_path)
    r.cfg.input_device = "MacBook"
    r.ctl.apply()
    assert r.rec.device_name == "MacBook Pro Microphone"
    r.watcher.info = {"name": "Universal Audio Thunderbolt", "srate": 48000, "source": "reaper"}
    r.ctl.tick()
    assert len(r.streams) == 1                                                         # REAPER's device does not matter now


def test_never_reopens_while_a_clip_is_recorded(tmp_path):
    r = Rig(tmp_path)
    r.ctl.apply()
    r.rec.start()
    r.watcher.info = {"name": "MacBook Pro Microphone", "srate": 48000, "source": "reaper"}
    r.ctl.tick()
    assert len(r.streams) == 1
    r.rec.stop()
    r.ctl.tick()
    assert len(r.streams) == 2


def test_clicking_a_channel_switches_and_saves_it(tmp_path):
    r = Rig(tmp_path)
    r.ctl.apply()
    r.choose(channel=3, pair=0, talk=0, meter=0)
    assert r.rec.channel == 3
    assert r.saved[-1] == {"input_channel": 3, "input_channels": 1, "talk_button": False}
    r.choose(channel=3, pair=1, talk=0, meter=0)
    assert (r.rec.channel, r.rec.n_channels) == (3, 2)
    assert r.saved[-1]["input_channels"] == 2


def test_list_open_meters_every_channel_and_publishes_levels(tmp_path):
    r = Rig(tmp_path)
    r.ctl.apply()
    assert r.rec.meter is False
    r.choose(channel=2, pair=0, talk=0, meter=1)
    assert r.rec.meter is True and r.streams[-1].kw["channels"] == 28                  # all channels, to meter each
    saved_before = len(r.saved)
    block = np.zeros((4800, 28))
    block[:, 4] = 0.5                                                                  # channel 5 is loud
    r.streams[-1].feed(block)
    r.ctl.publish()
    kv, chans = r.levels()
    assert kv["device"] == "Universal Audio Thunderbolt" and kv["channel"] == "2" and kv["meter"] == "1"
    assert len(chans) == 28 and chans[0][2] == "MIC/LINE 1" and chans[26][2] == "TALKBACK 1 (only while TALK is on)"
    assert float(chans[4][3]) == pytest.approx(-6.0, abs=0.2) and float(chans[0][3]) <= -100
    r.choose(channel=2, pair=0, talk=0, meter=0)                                       # list closed: back to the wanted channel only
    assert r.rec.meter is False and len(r.saved) == saved_before                        # opening the list is not saved
    r.ctl.publish()
    assert r.levels()[1] == []


def test_talk_button_mode_listens_on_the_talkback_channel(tmp_path):
    r = Rig(tmp_path)
    r.ctl.apply()
    r.choose(channel=1, pair=0, talk=1, meter=0)
    assert r.rec.channel == 27 and r.rec.tap is not None
    assert r.saved[-1]["talk_button"] is True
    block = np.zeros((2400, 28))
    block[:, 26] = 0.3                                                                 # TALK is on: sound on TALKBACK 1
    r.streams[-1].feed(np.zeros((2400, 28)))                                            # room first: the gate learns it
    for _ in range(4):
        r.streams[-1].feed(block)
    time.sleep(0.5)
    assert r.downs[:1] == ["down"]
    r.choose(channel=1, pair=0, talk=0, meter=0)
    assert r.rec.channel == 1 and r.rec.tap is None
    r.gate.close()


def test_talk_button_on_a_device_without_talkback_says_so(tmp_path):
    r = Rig(tmp_path, device="MacBook Pro Microphone")
    r.ctl.state["talk"] = True
    r.ctl.apply()
    assert r.rec.channel == 1 and "TALKBACK" in r.ctl.note


def test_bad_open_is_reported_once_and_not_retried(tmp_path):
    r = Rig(tmp_path)
    msgs = []
    r.ctl.hud = SimpleNamespace(write=lambda *a, **k: msgs.append(a))

    def boom(**kw):
        raise OSError("no permission")
    r.rec._factory = boom
    r.ctl.apply()
    r.ctl.tick()
    r.ctl.tick()
    assert len(msgs) == 1 and "no permission" in msgs[0][1]


def test_start_forgets_a_leftover_choice(tmp_path):
    r = Rig(tmp_path)
    (r.spool / "voice_input.json").write_text('{"channel":9,"meter":1}')
    r.ctl.start()
    r.ctl.close()
    assert not (r.spool / "voice_input.json").exists() and r.rec.meter is False


# ---- config.toml ----------------------------------------------------------------------------------------------
def test_save_user_values_replaces_or_adds_top_level_keys_only(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('# mine\ninput_channel = 1\n[vague]\ninput_channel = 99\n')
    save_user_values({"input_channel": 27, "talk_button": True, "input_device": "x y"}, p)
    text = p.read_text()
    assert "# mine" in text and "input_channel = 27" in text and "input_channel = 99" in text
    import tomllib
    d = tomllib.loads(text)
    assert d["input_channel"] == 27 and d["talk_button"] is True and d["input_device"] == "x y" and d["vague"]["input_channel"] == 99


# ---- the bridge op --------------------------------------------------------------------------------------------
def test_lua_bridge_reports_the_open_audio_device(tmp_path):
    pytest.importorskip("lupa")
    from lua_harness import LuaBridge
    b = LuaBridge(tmp_path, device="Universal Audio Thunderbolt", srate=96000)
    assert b.ok("audio_device") == {"input": "Universal Audio Thunderbolt", "output": "Universal Audio Thunderbolt",
                                    "srate": 96000, "bsize": 512, "open": True}
    assert b.R.calls is not None


def test_lua_bridge_with_no_open_device(tmp_path):
    pytest.importorskip("lupa")
    from lua_harness import LuaBridge
    r = LuaBridge(tmp_path, no_device=True).ok("audio_device")
    assert r.get("input") is None and r["open"] is False


def test_mock_client_answers_audio_device():
    from reaper_voice.reaper_bridge.mock import MockReaperClient
    r = MockReaperClient().call("audio_device", {})
    assert r["ok"] and r["result"]["input"] == "Mock Interface"


# ---- Ollama for developers ------------------------------------------------------------------------------------
def _manifest(root, model="qwen2.5:3b-instruct"):
    name, _, tag = model.partition(":")
    m = root / "manifests" / "registry.ollama.ai" / "library" / name
    m.mkdir(parents=True)
    (m / tag).write_text("{}")


def test_models_come_from_the_users_ollama_folder_when_it_has_the_model(tmp_path, monkeypatch):
    monkeypatch.setenv("REAPER_VOICE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "mine"))
    monkeypatch.delenv("REAPER_VOICE_OLLAMA_MODELS", raising=False)
    assert rt.models_dir("qwen2.5:3b-instruct") == tmp_path / "home" / "models" / "ollama"      # not there yet: own folder
    assert not rt.pulled("qwen2.5:3b-instruct")
    _manifest(tmp_path / "mine")
    assert rt.models_dir("qwen2.5:3b-instruct") == tmp_path / "mine"                           # no second copy
    assert rt.pulled("qwen2.5:3b-instruct")
    assert rt.models_dir("other:1b") == tmp_path / "home" / "models" / "ollama"


def test_installed_ollama_is_found_for_developers(tmp_path, monkeypatch):
    fake = tmp_path / "ollama"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.delenv("REAPER_VOICE_OLLAMA_BIN", raising=False)
    monkeypatch.setattr(rt, "ROOT", tmp_path / "nowhere" / "repo")
    monkeypatch.setattr(rt.shutil, "which", lambda n: str(fake))
    assert rt.bundled_binary() == fake


def test_installed_ollama_starts_on_11435_with_the_users_models(tmp_path, monkeypatch, private_port):
    import stat
    import sys
    from test_ollama_runtime import FAKE
    log = tmp_path / "env.txt"
    binary = tmp_path / "ollama"
    binary.write_text(FAKE.format(py=sys.executable).replace(
        "import json, os, sys", f"import json, os, sys\nopen({str(log)!r}, 'w').write(os.environ['OLLAMA_MODELS'] + ' ' + os.environ['OLLAMA_HOST'])"))
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    _manifest(tmp_path / "mine")
    monkeypatch.setenv("REAPER_VOICE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("REAPER_VOICE_OLLAMA_BIN", str(binary))
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "mine"))
    monkeypatch.delenv("REAPER_VOICE_OLLAMA_MODELS", raising=False)
    monkeypatch.setattr(rt, "SYSTEM_HOST", "http://127.0.0.1:9")
    c = SimpleNamespace(llm_backend="auto", llm_model="qwen2.5:3b-instruct", ollama_host="x")
    try:
        rt.resolve(c)
        assert (c.llm_backend, c.ollama_host) == ("ollama", rt.HOST)
        assert log.read_text() == f"{tmp_path / 'mine'} 127.0.0.1:{private_port}"
    finally:
        rt.stop()
    assert not rt._alive(rt.HOST)


def test_dev_default_backend_is_auto():
    from reaper_voice.config import ROOT, Settings, load_settings
    assert Settings().llm_backend == "auto"
    assert load_settings(ROOT / "config.toml", env={}).llm_backend == "auto"
