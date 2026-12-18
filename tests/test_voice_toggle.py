"""The REAPER toolbar toggle, the talk action and the HUD reader, under lupa with a fake REAPER and a fake shell.
Plus the Python side: hud.json, the pid file, spool push-to-talk, and the voice loop ending on SIGTERM or when REAPER quits."""
import json
import os
import time
from pathlib import Path

import numpy as np
import pytest

lupa = pytest.importorskip("lupa")
ROOT = Path(__file__).resolve().parents[1] / "reaper_side"
FAKE = Path(__file__).with_name("fake_reaper.lua")


class Shell:
    """Records every process the toggle spawns (reaper.ExecProcess, no wait). Nothing else can run a command."""

    def __init__(self):
        self.cmds: list[str] = []

    def __call__(self, cmd):
        self.cmds.append(cmd)
        return ""


class Rig:
    def __init__(self, tmp_path, script, kb=True):
        self.lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        self.res = tmp_path / "res"
        self.spool = self.res / "Scripts" / "reaper_voice_spool"
        self.spool.mkdir(parents=True)
        g = self.lua.globals()
        g["__resource_path"] = str(self.res)
        g["__mkdir"] = lambda p: os.makedirs(p, exist_ok=True)
        g["__listdir"] = lambda p: self.lua.table_from(sorted(os.listdir(p)) if os.path.isdir(p) else [])
        g["REAPER_VOICE_TEST"] = True
        g["REAPER_VOICE_HOME"] = str(tmp_path / "home")
        (tmp_path / "home").mkdir()
        (tmp_path / "home" / "repo_path").write_text("/opt/rv\n")
        self.R = self.lua.execute(FAKE.read_text()).new(self.lua.table_from({}))
        g["reaper"] = self.R
        self.lua.execute("""
          local R = reaper
          R.toggles, R.runs = {}, {}
          function R.get_action_context() return true, "x.lua", 0, 55000 end
          function R.SetToggleCommandState(sec, cmd, st) R.toggles[cmd] = st; return true end
          function R.RefreshToolbar2(sec, cmd) R.refreshed = cmd end
          function R.NamedCommandLookup(name) return ({ _RSaaa = 60001, _RSbbb = 60002 })[name] or 0 end
          local old = R.Main_OnCommand
          function R.Main_OnCommand(id, f) R.runs[#R.runs + 1] = id; old(id, f) end
          local oldget = R.GetToggleCommandState
          function R.GetToggleCommandState(id) return R.toggles[id] or oldget(id) end
        """)
        if kb:
            (self.res / "reaper-kb.ini").write_text(
                'SCR 4 0 RSaaa "Custom: reaper_voice_bridge.lua" reaper_voice_bridge.lua\n'
                'SCR 4 0 RSbbb "Custom: reaper_voice_hud.lua" "Some Folder/reaper_voice_hud.lua"\n')
        self.T = self.lua.execute((ROOT / script).read_text())
        self.sh = Shell()
        if hasattr(self.T, "spawn") and self.T.spawn is not None:
            self.T.spawn = lambda cmd: self.sh(cmd)
            # REAPER's main thread must never wait on a shell: popen and os.execute are booby-trapped
            self.lua.execute("io.popen = function() error('io.popen blocks REAPER') end; "
                             "os.execute = function() error('os.execute blocks REAPER') end")

    def loop_up(self, age=0):
        """What the Python loop does within a second of starting."""
        (self.spool / "voice.pid").write_text("4242")
        (self.spool / "voice.alive").write_text(str(int(time.time() - age)))

    def loop_obeys_stop(self):
        (self.spool / "voice.stop").unlink()
        (self.spool / "voice.alive").unlink()
        (self.spool / "voice.pid").unlink()

    def beat(self, age=0):
        (self.spool / "heartbeat").write_text(str(int(time.time() - age)))

    def runs(self):
        return list(self.R.runs.values())


def test_toggle_on_starts_bridge_hud_and_voice(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    r.beat()
    assert r.T.click() == "started"
    assert r.runs() == [60002]                                         # HUD action only: the bridge is alive
    assert r.sh.cmds == ["/bin/sh /opt/rv/reaper_side/voice_launch.sh"]
    assert r.R.toggles[55000] == 1 and r.R.refreshed == 55000
    assert json.loads((r.spool / "hud.json").read_text())["status"] == "starting"


def test_toggle_does_not_restart_a_running_bridge(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    r.beat()
    r.T.click()
    assert 60001 not in r.runs()


def test_toggle_off_writes_stop_file_and_waits_without_blocking(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    t = clocked(r)
    r.beat()
    r.T.click()
    r.loop_up()
    n = len(r.sh.cmds)
    assert r.T.click() == "stopping"
    assert len(r.sh.cmds) == n                                         # no fork at all for a stop
    assert (r.spool / "voice.stop").exists() and r.R.toggles[55000] == 1   # button stays on until it is really gone
    assert json.loads((r.spool / "hud.json").read_text())["status"] == "stopping"
    r.loop_up()
    t[0] += 1
    r.T.tick()
    assert r.R.toggles[55000] == 1                                     # still alive: still waiting
    r.loop_obeys_stop()
    t[0] += 1
    r.T.tick()
    assert r.R.toggles[55000] == 0 and json.loads((r.spool / "hud.json").read_text())["status"] == "off"
    assert len(r.sh.cmds) == n and not (r.spool / "voice.pid").exists()
    assert not any("heartbeat" in c for c in r.sh.cmds)                 # bridge untouched


def test_toggle_kills_once_after_5s_when_the_loop_ignores_stop(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    t = clocked(r)
    r.beat()
    r.T.click()
    r.loop_up()
    n = len(r.sh.cmds)
    r.T.click()
    for _ in range(4):
        t[0] += 1
        r.loop_up()
        r.T.tick()
    assert len(r.sh.cmds) == n and r.R.toggles[55000] == 1
    t[0] += 1.5
    r.loop_up()
    r.T.tick()
    r.T.tick()
    assert r.sh.cmds[n:] == ["/bin/kill -KILL 4242"]                    # exactly one, no repeat
    assert r.R.toggles[55000] == 1                                     # alive file still fresh: not off yet
    t[0] += 1
    (r.spool / "voice.alive").write_text(str(int(time.time()) - 10))   # the process is gone
    r.T.tick()
    assert r.R.toggles[55000] == 0 and not (r.spool / "voice.stop").exists() and not (r.spool / "voice.pid").exists()


def test_one_fork_at_most_per_click_and_no_blocking_calls(tmp_path):
    src = (ROOT / "reaper_voice_toggle.lua").read_text()
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("--"))
    assert "io.popen" not in code and "os.execute" not in code and "sleep" not in code and "ps -p" not in code
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    r.beat()
    r.T.click()                                                        # on: 1 fork
    assert len(r.sh.cmds) == 1
    r.loop_up()
    r.T.click()                                                        # off: 0 forks
    assert len(r.sh.cmds) == 1
    # every tick is one bounded step: it returns, it never loops waiting
    for _ in range(50):
        r.T.tick()
    assert len(r.sh.cmds) <= 2


def test_second_click_while_the_loop_loads_stops_it(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    r.beat()
    r.T.click()                                                        # launched, voice.alive not there yet
    assert r.T.click() == "stopping" and (r.spool / "voice.stop").exists() and not (r.spool / "voice.starting").exists()


def test_click_after_a_script_restart_resumes_a_running_stop(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    t = clocked(r)
    r.loop_up()
    (r.spool / "voice.stop").write_text(str(int(time.time())))
    assert r.T.click() == "stopping" and r.sh.cmds == []
    r.loop_obeys_stop()
    t[0] += 1
    r.T.tick()
    assert r.R.toggles[55000] == 0


def test_stale_alive_file_and_stale_pid_start_voice(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    r.beat()
    (r.spool / "hud.json").write_text('{"status":"starting"}')           # left by the crashed run
    r.loop_up(age=60)                                                    # no process behind it any more
    assert r.T.click() == "started" and len(r.sh.cmds) == 1


def test_toggle_without_registered_bridge_says_so(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua", kb=False)
    r.T.click()
    assert any("not registered" in m for m in r.R.console.values())


def test_talk_action_flips_the_talk_file(tmp_path):
    r = Rig(tmp_path, "reaper_voice_talk.lua")
    r.lua.globals()["REAPER_VOICE_SPOOL"] = str(r.spool)
    assert r.T.press() == "1" and (r.spool / "talk").read_text() == "1" and r.R.toggles[55000] == 1
    assert r.T.press() == "0" and (r.spool / "talk").read_text() == "0" and r.R.toggles[55000] == 0


def test_hud_reader_parses_what_python_writes(tmp_path):
    from reaper_voice.hud import Hud
    r = Rig(tmp_path, "reaper_voice_hud.lua")
    Hud(r.spool).write("ready", 'Muted "Keys".', heard="mute keys")
    assert r.T.read() is True
    d = r.T.data
    assert d.status == "ready" and d.heard == "mute keys" and d.reply == 'Muted "Keys".' and d.ts > 0
    assert r.T.read() is False                                         # unchanged file is not parsed again


# ---------------------------------------------------------------- Python side
def test_hud_write_and_pid(tmp_path):
    from reaper_voice.hud import Hud, silent
    h = Hud(tmp_path)
    h.write("thinking", "x" * 2000, heard="y")
    d = json.loads((tmp_path / "hud.json").read_text())
    assert d["status"] == "thinking" and len(d["reply"]) == 600
    (tmp_path / "voice.pid").write_text("1")
    h.drop_pid()
    assert (tmp_path / "voice.pid").exists()                             # not ours: left alone
    (tmp_path / "voice.pid").write_text(str(os.getpid()))
    h.drop_pid()
    assert not (tmp_path / "voice.pid").exists()
    assert silent(np.zeros(16000, np.float32)) and not silent(np.full(16000, 1e-3, np.float32))


def test_spool_ptt(tmp_path):
    from reaper_voice.audio_input.ptt import PTT
    ev = []
    p = PTT(lambda: ev.append("down"), lambda: ev.append("up"))
    f = tmp_path / "talk"
    f.write_text("1")                                                    # left over from before: reset to 0 on start
    p.add_spool(f, poll_s=0.005, debounce_s=0)
    time.sleep(0.05)
    assert ev == [] and f.read_text() == "0"
    f.write_text("1")
    time.sleep(0.05)
    f.write_text("0")
    time.sleep(0.05)
    p.close()
    assert ev == ["down", "up"]


class NoMic:
    device_name, native_sr, info = "fake", 16000, {}

    def open(self):
        pass

    def close(self):
        pass


class FakeClient:
    def __init__(self, dirpath):
        self.dir, self.up = dirpath, True

    def alive(self):
        return self.up

    def get_state(self):
        return {"tracks": []}


def test_voice_loop_ends_when_reaper_is_gone_and_on_sigterm(tmp_path, monkeypatch):
    import signal
    from reaper_voice import main as M
    from reaper_voice.config import Settings
    from reaper_voice.hud import Hud
    monkeypatch.setattr("reaper_voice.stt.get_transcriber", lambda name: type("T", (), {"warm": lambda self: None})())
    box = type("B", (), {"client": FakeClient(tmp_path)})()
    client = box.client
    client.up = False
    (tmp_path / "voice.pid").write_text(str(os.getpid()))
    M.voice_loop(box, Settings(), None, "spool", Hud(tmp_path), offline_exit_s=0.2, install_signal=False,
                 recorder=NoMic())
    d = json.loads((tmp_path / "hud.json").read_text())
    assert d["status"] == "off" and "REAPER is gone" in d["reply"] and not (tmp_path / "voice.pid").exists()
    client.up = True
    seen = {}
    real = signal.signal

    def grab(sig, fn):
        seen["fn"] = fn
        return real(sig, signal.SIG_DFL) if False else None
    monkeypatch.setattr(signal, "signal", grab)
    import threading
    threading.Timer(0.3, lambda: seen["fn"](signal.SIGTERM, None)).start()
    M.voice_loop(box, Settings(), None, "spool", Hud(tmp_path), recorder=NoMic())
    assert json.loads((tmp_path / "hud.json").read_text())["reply"] == "Voice control is off."


# ---------------------------------------------------------------- start race, crash handling
def clocked(r):
    t = [100.0]
    r.T.now = lambda: t[0]
    return t


def test_toggle_waits_for_a_fresh_heartbeat_before_starting_python(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    t = clocked(r)
    assert r.T.click() == "waiting" and 60001 in r.runs()                # bridge launched, no heartbeat yet
    assert r.sh.cmds == []
    assert "Waiting for the REAPER bridge" in (r.spool / "hud.json").read_text() and r.R.toggles[55000] == 1
    t[0] += 5
    r.T.tick()
    assert r.sh.cmds == []                      # still no heartbeat: never races ahead
    r.beat()
    t[0] += 1
    r.T.tick()
    assert len(r.sh.cmds) == 1 and (r.spool / "voice.starting").read_text().startswith("launch")


def test_toggle_gives_up_when_the_bridge_never_starts(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    t = clocked(r)
    r.T.click()
    t[0] += 31
    r.T.tick()
    d = json.loads((r.spool / "hud.json").read_text())
    assert d["status"] == "error" and "bridge did not start" in d["reply"] and "reaper_voice_bridge.lua" in d["reply"]
    assert r.R.toggles[55000] == 0 and r.sh.cmds == []
    assert not (r.spool / "voice.starting").exists()


def test_second_click_while_waiting_cancels(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    clocked(r)
    r.T.click()
    assert r.T.click() == "cancelled"
    assert r.R.toggles[55000] == 0 and json.loads((r.spool / "hud.json").read_text())["status"] == "off"
    r.beat()
    r.T.tick()
    assert r.sh.cmds == []


def test_stale_starting_marker_is_cleaned_on_the_next_click(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    r.beat()
    (r.spool / "voice.starting").write_text(str(int(time.time()) - 500))
    assert r.T.click() == "started" and (r.spool / "voice.starting").read_text().startswith("launch")   # the old one was replaced


def test_dead_process_after_launch_shows_the_log_error_and_button_off(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    t = clocked(r)
    r.beat()
    r.T.click()
    (tmp_path / "home" / "logs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "home" / "logs" / "voice.log").write_text("Traceback\n  File x\nBridgeOffline: REAPER bridge is not running\n")
    (r.spool / "voice.exit").write_text("1")                             # voice_launch.sh: the loop ended with a failure
    t[0] += 1
    r.T.tick()
    d = json.loads((r.spool / "hud.json").read_text())
    assert d["status"] == "error" and "BridgeOffline: REAPER bridge is not running" in d["reply"]
    assert r.R.toggles[55000] == 0 and r.sh.cmds.count(r.sh.cmds[0]) == 1


def test_loop_that_never_shows_alive_fails_after_30s(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    t = clocked(r)
    r.beat()
    r.T.click()
    t[0] += 31
    r.T.tick()
    assert json.loads((r.spool / "hud.json").read_text())["status"] == "error" and r.R.toggles[55000] == 0


def test_live_process_after_launch_is_left_alone(tmp_path):
    r = Rig(tmp_path, "reaper_voice_toggle.lua")
    t = clocked(r)
    r.beat()
    r.T.click()
    r.loop_up()
    t[0] += 1
    r.T.tick()
    assert json.loads((r.spool / "hud.json").read_text())["status"] == "starting" and r.R.toggles[55000] == 1
    assert not (r.spool / "voice.starting").exists()
    assert len(r.sh.cmds) == 1


def test_liveness_thread_writes_alive_and_obeys_stop(tmp_path):
    from reaper_voice.hud import Hud, Liveness
    exits = []
    lv = Liveness(Hud(tmp_path), exit_fn=exits.append)
    assert lv.beat() is False
    assert int((tmp_path / "voice.alive").read_text()) >= int(time.time()) - 1
    (tmp_path / "voice.pid").write_text(str(os.getpid()))
    (tmp_path / "voice.stop").write_text("1")
    assert lv.beat() is True
    assert not (tmp_path / "voice.alive").exists() and not (tmp_path / "voice.stop").exists() and not (tmp_path / "voice.pid").exists()
    assert json.loads((tmp_path / "hud.json").read_text())["status"] == "off"


def test_python_wait_for_bridge_retries_then_succeeds(tmp_path, monkeypatch):
    from reaper_voice import main as M
    from reaper_voice.config import Settings
    from reaper_voice.hud import Hud
    monkeypatch.setenv("REAPER_VOICE_SPOOL_DIR", str(tmp_path))
    now = [0.0]
    calls = []

    def sleep(d):
        now[0] += d
        calls.append(d)
        if len(calls) == 3:                                              # the bridge comes up
            (tmp_path / "heartbeat").write_text(str(int(time.time())))
            (tmp_path / "state.json").write_text(json.dumps({"ts": time.time(), "state": {"tracks": [], "project": {"name": "p"}}}))
    cfg = Settings(dry_run=False)
    c = M.wait_for_bridge(cfg, Hud(tmp_path), sleep=sleep, clock=lambda: now[0])
    assert len(calls) == 3 and c.alive()
    assert json.loads((tmp_path / "hud.json").read_text())["reply"] == "waiting for REAPER bridge"


def test_python_wait_for_bridge_gives_up_with_the_fix(tmp_path, monkeypatch):
    from reaper_voice import main as M
    from reaper_voice.config import Settings
    from reaper_voice.hud import Hud
    from reaper_voice.reaper_bridge.client import BridgeOffline
    monkeypatch.setenv("REAPER_VOICE_SPOOL_DIR", str(tmp_path))
    now = [0.0]
    with pytest.raises(BridgeOffline, match="did not answer in 30 s.*reaper_voice_bridge.lua"):
        M.wait_for_bridge(Settings(dry_run=False), Hud(tmp_path), sleep=lambda d: now.__setitem__(0, now[0] + d),
                          clock=lambda: now[0])


def test_busy_bridge_is_not_offline(tmp_path):
    from reaper_voice.reaper_bridge.spool import SpoolClient
    c = SpoolClient(tmp_path)
    (tmp_path / "in").mkdir()
    (tmp_path / "heartbeat").write_text(str(int(time.time()) - 10))
    assert not c.alive() and not c.busy()                                # nothing pending: really stale
    (tmp_path / "in" / "x.json").write_text("{}")
    assert c.busy()
    (tmp_path / "heartbeat").write_text(str(int(time.time()) - 600))
    assert not c.busy()                                                  # too old: gone


def test_fatal_error_in_voice_mode_writes_hud_error_and_removes_pid(tmp_path, monkeypatch):
    from reaper_voice import main as M
    monkeypatch.setenv("REAPER_VOICE_SPOOL_DIR", str(tmp_path))
    (tmp_path / "voice.pid").write_text(str(os.getpid()))

    def boom(*a, **k):
        raise RuntimeError("model file missing")
    monkeypatch.setattr(M, "wait_for_bridge", boom)
    a = M.argparse.Namespace(hud=True, mock=False, no_llm=True, ptt="spool")
    from reaper_voice.config import Settings
    assert M.run_voice(a, Settings()) == 1
    d = json.loads((tmp_path / "hud.json").read_text())
    assert d["status"] == "error" and "model file missing" in d["reply"] and "voice.log" in d["reply"]
    assert not (tmp_path / "voice.pid").exists()
