"""The loader (reaper_side/reaper_voice_bridge.lua) runs the core file and swaps in a newer one while REAPER runs."""
import json
import shutil

import pytest

from lua_harness import BRIDGE_LUA, FAKE_LUA, LOADER_LUA

lupa = pytest.importorskip("lupa")


class Rig:
    def __init__(self, tmp_path, with_core=True):
        self.dir = tmp_path / "scripts"
        self.dir.mkdir()
        self.spool = tmp_path / "spool"
        (self.dir / "spool_dir.txt").write_text(str(self.spool))            # the core reads this next to its own file
        self.core = self.dir / "reaper_voice_bridge_core.lua"
        if with_core:
            shutil.copy(BRIDGE_LUA, self.core)
        resource = tmp_path / "resource"
        resource.mkdir()
        self.lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        import os
        g = self.lua.globals()
        g["__resource_path"] = str(resource)
        g["__mkdir"] = lambda p: os.makedirs(p, exist_ok=True)
        g["__listdir"] = lambda p: self.lua.table_from(sorted(os.listdir(p)) if os.path.isdir(p) else [])
        g["REAPER_VOICE_TEST"] = True
        g["REAPER_VOICE_CORE_PATH"] = str(self.core)
        self.R = self.lua.execute(FAKE_LUA.read_text()).new(self.lua.table_from({}))
        g["reaper"] = self.R
        self.L = self.lua.execute(LOADER_LUA.read_text())
        self.L.start()

    def log(self):
        return (self.spool / "bridge.log").read_text()

    def version(self):
        self.L.tick(True)
        self.R.GetPlayState()
        return json.loads((self.spool / "state.json").read_text())["state"]["bridge"]

    def write_core(self, text):
        self.core.write_text(text)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_loader_runs_the_core_and_reports_itself(rig):
    br = rig.version()
    assert br["version"] == "0.10.0-batch3c" and br["loader"]["loader"] == "1" and br["loader"]["reloads"] == 1
    assert (rig.spool / "heartbeat").exists()
    assert rig.R.action_options == 7                                          # restart on re-launch + toggle on
    assert "start 0.10.0-batch3c (loader 1, load 1)" in rig.log()
    assert len(rig.R.deferred) == 1                                           # the loop is scheduled


def test_new_core_file_is_picked_up_without_a_restart(rig):
    assert rig.version()["version"] == "0.10.0-batch3c"
    rig.write_core(BRIDGE_LUA.read_text().replace('"0.10.0-batch3c"', '"9.9.9-test"'))
    br = rig.version()
    assert br["version"] == "9.9.9-test" and br["loader"]["reloads"] == 2
    log = rig.log()
    assert "exit (replaced by a newer file)" in log and "start 9.9.9-test (loader 1, load 2)" in log
    assert "hot reload done: now 9.9.9-test" in log
    assert (rig.spool / "heartbeat").exists()                                  # the swap did not remove the heartbeat


def test_bad_new_file_keeps_the_old_code_and_is_tried_once(rig):
    rig.write_core("this is not lua ((")
    assert rig.version()["version"] == "0.10.0-batch3c"
    rig.version(), rig.version()
    assert rig.log().count("does not compile") == 1
    rig.write_core("error('top level boom')")
    assert rig.version()["version"] == "0.10.0-batch3c" and "failed while loading" in rig.log()
    rig.write_core("return {}")
    rig.L.tick(True)
    assert "is not a bridge core" in rig.log()
    rig.write_core(BRIDGE_LUA.read_text().replace('"0.10.0-batch3c"', '"9.9.9-fixed"'))
    assert rig.version()["version"] == "9.9.9-fixed"                            # a fixed file loads


def test_core_missing_at_start_then_installed(tmp_path):
    rig = Rig(tmp_path, with_core=False)
    assert rig.L.tick() is True                                                # nothing to run yet, still looping
    rig.write_core(BRIDGE_LUA.read_text().replace('"0.10.0-batch3c"', '"1.2.3"'))
    assert rig.version()["version"] == "1.2.3"


def test_requests_keep_working_across_a_reload(rig):
    import time
    rig.R.add_track("Kick", 0)
    def send(op, args=None):
        rid = f"r{time.time_ns()}"
        (rig.spool / "in" / f"{time.time_ns():020d}-{rid}.json").write_text(json.dumps(
            {"id": rid, "op": op, "args": args or {}, "ts": time.time()}))
        rig.L.tick()
        return json.loads((rig.spool / "out" / f"{rid}.json").read_text())
    assert send("get_tempo")["ok"]
    rig.write_core(BRIDGE_LUA.read_text().replace('"0.10.0-batch3c"', '"9.9.9-test"'))
    rig.L.tick(True)
    r = send("get_state")
    assert r["ok"] and r["result"]["state"]["bridge"]["version"] == "9.9.9-test"
    assert len(r["result"]["state"]["tracks"]) == 1


def test_older_instance_stops_when_a_newer_one_starts(rig):
    assert rig.L.tick() is True
    rig.R.SetExtState("reaper_voice", "bridge_token", "someone-else")           # a second launch wrote its token
    assert rig.L.tick() is False
    rig.R.atexit_fn()
    assert "exit (superseded by a newer instance)" in rig.log()
    assert (rig.spool / "heartbeat").exists()                                   # the newer instance owns the heartbeat file


def test_exit_removes_heartbeat_and_logs(rig):
    rig.R.atexit_fn()
    assert "exit (stopped)" in rig.log() and not (rig.spool / "heartbeat").exists()
    assert rig.R.action_options == 8


def test_failing_step_does_not_stop_the_loop(rig):
    rig.lua.execute("reaper.EnumerateFiles = function() error('disk gone') end")
    assert rig.L.tick() is True
    assert "ERROR in loop: " in rig.log() and "disk gone" in rig.log()
