"""Apollo reads exact zeros: diagnostics, the honest mic message, TALK mode HUD state, TALKBACK channel warning, logging."""
import logging

import numpy as np

from reaper_voice.hud import MIC_HELP, Hud, silence_help
from test_device_follow import Rig


def test_exact_zero_clip_is_marked_digital_zero(tmp_path):
    r = Rig(tmp_path)
    r.ctl.apply()
    r.rec.start()
    r.streams[0].feed(np.zeros((4800, 28)))
    r.rec.stop()
    assert r.rec.info["digital_zero"] is True
    r.rec.start()
    r.streams[-1].feed(np.full((4800, 28), 1e-4))
    r.rec.stop()
    assert r.rec.info["digital_zero"] is False


def test_permission_text_only_when_every_device_is_zero():
    info = {"device": "Universal Audio Thunderbolt"}
    assert silence_help(info, probe=lambda skip: {"MacBook Pro Microphone": 0.0}) == MIC_HELP
    assert silence_help(info, probe=lambda skip: {}) == MIC_HELP
    msg = silence_help(info, probe=lambda skip: {"MacBook Pro Microphone": 0.02})
    assert "not the macOS microphone permission" in msg and "MacBook Pro Microphone" in msg and "TALK" in msg


def test_talkback_channel_as_normal_mic_warns_and_is_marked_in_the_list(tmp_path):
    r = Rig(tmp_path)
    r.ctl.state["channel"] = 27
    r.ctl.apply()
    assert "TALKBACK" in r.ctl.note and "only while TALK" in r.ctl.note
    r.ctl.state["meter"] = True
    r.ctl.apply()
    r.streams[-1].feed(np.zeros((480, 28)))
    r.ctl.publish()
    _, chans = r.levels()
    assert "only while TALK is on" in chans[26][2] and "only while" not in chans[0][2]


def test_talk_mode_opens_gate_and_hud_listens(tmp_path):
    r = Rig(tmp_path)
    r.hud = Hud(r.spool)
    r.ctl.hud = r.hud
    r.ctl.state["talk"] = True
    r.ctl.apply()
    s = r.streams[-1]
    s.feed(np.zeros((480, s.kw["channels"])))                              # the room first: the gate learns its floor from block 1
    for _ in range(30):
        s.feed(np.full((480, s.kw["channels"]), 0.1))
    import time
    time.sleep(0.4)                                                      # the gate runs on its own thread
    assert r.downs == ["down"] and r.gate.is_on
    r.ctl.publish()
    kv, _ = r.levels()
    assert kv["gate"] == "1" and float(kv["gate_db"]) > -30


def test_mode_change_clears_a_stale_error(tmp_path):
    r = Rig(tmp_path)
    r.hud = Hud(r.spool)
    r.ctl.hud = r.hud
    r.ctl.apply()
    r.hud.write("error", "heard 3.5 s, peak -120 dB")
    r.choose(talk=True)                                                  # the stream changes: ready text replaces the error
    assert r.hud.status == "ready" and "TALK" in (r.spool / "hud.json").read_text()
    r.hud.write("error", "old")
    r.choose(talk=True, meter=True)                                      # a meter toggle opens all channels: also replaced
    assert r.hud.status == "ready"


def test_zero_only_normal_mic_is_reported_once(tmp_path):
    r = Rig(tmp_path)
    r.hud = Hud(r.spool)
    r.ctl.hud = r.hud
    r.ctl.apply()
    for _ in range(60):
        r.streams[-1].feed(np.zeros((480, 28)))
    r.rec.opened_at -= 10
    r.ctl.watch(100.0)
    assert r.hud.status == "error" and "exact zeros" in (r.spool / "hud.json").read_text()
    r.hud.write("ready", "x")
    r.ctl.watch(101.0)
    assert r.hud.status == "ready"                                       # said once


def test_setup_logging_sends_info_to_stderr_not_timing(tmp_path, capfd):
    from reaper_voice.timing import setup_logging
    setup_logging(str(tmp_path), "INFO")
    logging.getLogger("reaper_voice.audio").info("input open: test")
    logging.getLogger("reaper_voice.timing").info("{}")
    err = capfd.readouterr().err
    assert "input open: test" in err and err.count("reaper_voice.timing") == 0
