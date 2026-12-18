"""SpoolClient against a fake spool responder (the Lua script's side of the protocol, backed by the mock)."""
import json
import os
import time
from datetime import date

import pytest

from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings
from reaper_voice.reaper_bridge import protocol
from reaper_voice.reaper_bridge.client import BridgeOffline, make_client
from reaper_voice.reaper_bridge.dry_run import DryRunClient
from reaper_voice.reaper_bridge.mock import MockReaperClient
from reaper_voice.reaper_bridge.spool import SpoolClient, default_spool_dir


class FakeResponder:
    """Same file protocol as reaper_voice_bridge.lua. step() handles every request waiting in in/."""

    def __init__(self, spool, mock=None, clock=time.time, heartbeat=True):
        self.dir, self.mock, self.clock = spool, mock or MockReaperClient(), clock
        self.seen: list[dict] = []
        self.silent = False            # True: read nothing, answer nothing
        self.fail_with: dict | None = None
        (spool / "in").mkdir(parents=True, exist_ok=True)
        (spool / "out").mkdir(exist_ok=True)
        if heartbeat:
            self.beat()
            self.write_state()

    def beat(self):
        (self.dir / "heartbeat").write_text(str(int(self.clock())))

    def write_state(self):
        tmp = self.dir / "state.json.tmp"
        tmp.write_text(json.dumps({"ts": self.clock(), "state": self.mock.get_state()}))
        os.replace(tmp, self.dir / "state.json")

    def step(self):
        self.beat()
        if self.silent:
            return
        for f in sorted((self.dir / "in").glob("*.json")):
            req = json.loads(f.read_text())
            f.unlink()
            self.seen.append(req)
            if self.fail_with is not None:
                reply = {"id": req["id"], "ok": False, "error": self.fail_with}
            else:
                r = self.mock.call(req["op"], req["args"], req.get("undo_label"))
                reply = {"id": req["id"], **r}
            if not protocol.is_read(req["op"]):
                self.write_state()
            tmp = self.dir / "out" / f"{req['id']}.json.tmp"
            tmp.write_text(json.dumps(reply))
            os.replace(tmp, self.dir / "out" / f"{req['id']}.json")


@pytest.fixture
def spool(tmp_path):
    return tmp_path / "spool"


@pytest.fixture
def live(spool):
    resp = FakeResponder(spool)
    return SpoolClient(spool, sleep=lambda s: resp.step()), resp


# ---------------- liveness ----------------
def test_offline_when_no_heartbeat(spool, monkeypatch):
    c = SpoolClient(spool)
    assert not c.alive()
    assert c.call("transport", {"action": "play"})["error"]["code"] == "bridge_offline"
    with pytest.raises(BridgeOffline, match="not running"):
        c.get_state()
    monkeypatch.setenv("REAPER_VOICE_SPOOL_DIR", str(spool))
    with pytest.raises(BridgeOffline, match="Script: reaper_voice_bridge.lua"):
        make_client(Settings())


def test_stale_heartbeat_is_offline(spool):
    now = [1000.0]
    FakeResponder(spool, clock=lambda: now[0])
    c = SpoolClient(spool, clock=lambda: now[0])
    assert c.alive()
    now[0] += 2.9
    assert c.alive()
    now[0] += 0.2
    assert not c.alive()
    assert c.call("get_state", {})["error"]["code"] == "bridge_offline"


def test_default_spool_dir_env_and_platform(monkeypatch, tmp_path):
    monkeypatch.setenv("REAPER_VOICE_SPOOL_DIR", str(tmp_path / "x"))
    assert default_spool_dir() == tmp_path / "x"
    monkeypatch.delenv("REAPER_VOICE_SPOOL_DIR")
    assert default_spool_dir().name == "reaper_voice_spool" and default_spool_dir().parent.name == "Scripts"


def test_make_client_live_dry_run_and_mock(spool, monkeypatch):
    monkeypatch.setenv("REAPER_VOICE_SPOOL_DIR", str(spool))
    assert isinstance(make_client(Settings(dry_run=True)), DryRunClient)          # offline: wraps the mock
    assert isinstance(make_client(Settings(dry_run=True)).inner, MockReaperClient)
    assert isinstance(make_client(Settings(), mock=True), MockReaperClient)
    resp = FakeResponder(spool)
    c = make_client(Settings())
    assert isinstance(c, SpoolClient)
    dry = make_client(Settings(dry_run=True))                                      # bridge running: reads are live
    assert isinstance(dry, DryRunClient) and isinstance(dry.inner, SpoolClient)
    resp.mock.call("transport", {"action": "play"})
    resp.write_state()
    assert dry.get_state()["transport"] == "playing"


# ---------------- calls ----------------
def test_call_roundtrip_request_shape_and_cleanup(live, spool):
    c, resp = live
    g = resp.mock.get_state()["tracks"][0]["guid"]
    r = c.call("set_track_state", {"guids": [g], "state": "mute"}, "Voice: mute")
    assert r == {"ok": True, "result": {"changed": 1}}
    req = resp.seen[0]
    assert set(req) == {"id", "op", "args", "undo_label", "ts"}
    assert req["op"] == "set_track_state" and req["undo_label"] == "Voice: mute" and abs(req["ts"] - time.time()) < 5
    assert list((spool / "in").iterdir()) == [] and list((spool / "out").iterdir()) == []   # nothing left behind
    assert resp.mock.get_state()["tracks"][0]["muted"] is True


def test_requests_are_written_atomically(spool):
    """The request appears under its final name only when complete (written as .tmp, then renamed)."""
    names = []

    def watch(_):
        names.extend(p.name for p in (spool / "in").iterdir())
        for p in (spool / "in").glob("*.json"):
            json.loads(p.read_text())                       # always complete JSON
        resp.step()

    resp = FakeResponder(spool)
    SpoolClient(spool, sleep=watch).call("transport", {"action": "play"})
    assert names and all(n.endswith(".json") and not n.endswith(".tmp") for n in names)


def test_request_files_sort_in_send_order(live, spool):
    c, resp = live
    resp.silent = True
    c.timeout = 0.01
    c.call("transport", {"action": "play"})
    time.sleep(0.002)
    c.call("transport", {"action": "stop"})
    # timed-out requests are withdrawn, so a late bridge never runs old commands
    assert list((spool / "in").iterdir()) == []


def test_invalid_request_never_hits_the_spool(live, spool):
    c, resp = live
    assert c.call("nope", {})["error"]["code"] == "unknown_op"
    assert c.call("transport", {})["error"]["code"] == "bad_args"
    assert resp.seen == []


def test_error_reply_passthrough(live):
    c, resp = live
    resp.fail_with = {"code": "no_free_band", "message": "all ReaEQ bands in use"}
    assert c.call("transport", {"action": "play"}) == protocol.error("no_free_band", "all ReaEQ bands in use")
    resp.fail_with = {}
    assert c.call("transport", {"action": "play"})["error"]["code"] == "refused"


def test_timeout_withdraws_request(spool):
    resp = FakeResponder(spool)
    resp.silent = True
    now = [time.time()]

    def sleep(s):
        now[0] += 0.5
        resp.beat()                                     # bridge alive but not answering (modal dialog)

    c = SpoolClient(spool, timeout=2.0, clock=lambda: now[0], sleep=sleep)
    r = c.call("transport", {"action": "play"})
    assert r["error"]["code"] == "timeout" and "dialog" in r["error"]["message"]
    assert list((spool / "in").iterdir()) == []


def test_bridge_dies_while_waiting(spool):
    resp = FakeResponder(spool)
    resp.silent = True
    now = [time.time()]
    c = SpoolClient(spool, timeout=30, clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + 1.0))
    r = c.call("transport", {"action": "play"})
    assert r["error"]["code"] == "bridge_offline"
    assert list((spool / "in").iterdir()) == []


def test_busy_bridge_with_stale_heartbeat_is_not_offline(spool):
    """Step 6: list_installed_fx blocked REAPER's loop 2.5 s, the integer heartbeat aged past 3 s and the
    client gave up while the reply was being written. A consumed request + present heartbeat = busy."""
    resp = FakeResponder(spool)
    now = [time.time()]
    t0 = now[0]
    held = []

    def sleep(_):
        now[0] += 0.5
        if not held:                                    # take the request, then go quiet (no beats)
            held.extend(sorted((spool / "in").glob("*.json")))
            for f in held:
                req = json.loads(f.read_text()); f.unlink(); held[held.index(f)] = req
        elif now[0] - t0 >= 4.5:                        # answer after 4.5 s, heartbeat 4+ s old
            req = held[0]
            (spool / "out" / f"{req['id']}.json").write_text(json.dumps({"id": req["id"], "ok": True, "result": {"fx": ["ReaEQ"]}}))

    c = SpoolClient(spool, timeout=15, clock=lambda: now[0], sleep=sleep)
    r = c.call("list_installed_fx", {})
    assert r == {"ok": True, "result": {"fx": ["ReaEQ"]}}


def test_bridge_exit_mid_op_is_offline(spool):
    resp = FakeResponder(spool)
    now = [time.time()]

    def sleep(_):
        now[0] += 0.5
        for f in (spool / "in").glob("*.json"):
            f.unlink()                                  # took the request ...
        (spool / "heartbeat").unlink(missing_ok=True)   # ... then the script ended (atexit)

    c = SpoolClient(spool, timeout=15, clock=lambda: now[0], sleep=sleep)
    r = c.call("transport", {"action": "play"})
    assert r["error"]["code"] == "bridge_offline" and "restarts it" in r["error"]["message"]


def test_failed_fx_list_is_not_cached(spool):
    from reaper_voice.agent.tools import Toolbox
    calls = []

    class C:
        def call(self, op, args, label=None):
            calls.append(op)
            return {"ok": False, "error": {"code": "bridge_offline", "message": "x"}} if len(calls) == 1 \
                else {"ok": True, "result": {"fx": ["ReaEQ"]}}
    box = Toolbox(C(), Settings())
    names = lambda: [e.name for e in box._fx_list().entries]
    assert names() == [] and names() == ["ReaEQ"] and names() == ["ReaEQ"]
    assert calls == ["list_installed_fx", "list_installed_fx"]


def test_partial_reply_file_is_retried(spool):
    FakeResponder(spool)
    state = {}

    def sleep(_):
        out = spool / "out"
        if "id" not in state:                              # first poll: request arrives, reply is half written
            f = next((spool / "in").glob("*.json"))
            state["id"] = json.loads(f.read_text())["id"]
            f.unlink()
            (out / f"{state['id']}.json").write_text('{"id": "x", "ok": tr')
        else:                                              # second poll: the writer finished
            (out / f"{state['id']}.json").write_text(json.dumps({"id": state["id"], "ok": True, "result": []}))

    r = SpoolClient(spool, sleep=sleep, timeout=5).call("transport", {"action": "play"})
    assert r == {"ok": True, "result": {}}              # an empty Lua table encodes as [], normalised to {}


# ---------------- state ----------------
def test_get_state_uses_fresh_file_without_a_request(live):
    c, resp = live
    st = c.get_state()
    assert st["tracks"] and st["last_take"] is None and st["last_touched"] is None
    assert resp.seen == []


def test_get_state_refreshes_a_stale_file_with_a_roundtrip(spool):
    now = [time.time()]
    resp = FakeResponder(spool, clock=lambda: now[0])
    c = SpoolClient(spool, clock=lambda: now[0], sleep=lambda s: resp.step())
    resp.mock.call("transport", {"action": "play"})                # state.json is now behind
    now[0] += 2.0
    assert c.get_state()["transport"] == "stopped"                 # 2 s old but within 3 s: used as is
    now[0] += 1.5
    resp.beat()
    assert c.get_state()["transport"] == "playing"                 # 3.5 s old: asked the bridge
    assert [r["op"] for r in resp.seen] == ["get_state"]


def test_state_read_through_call(live):
    c, _ = live
    r = c.call("get_state", {})
    assert r["ok"] and "tracks" in r["result"]["state"]


# ---------------- the real tools over the live client ----------------
def run_commands(client, mock):
    box = Toolbox(client, Settings(), today=lambda: date(2026, 12, 17))
    out = [box.run("transport_control", {"action": "play"}),
           box.run("set_track_state", {"track": "Keys", "state": "mute"}),
           box.run("set_track_volume_db", {"track": "Lead Vox", "db": -3.0}),
           box.run("manage_marker", {"action": "add", "name": "Verse"}),
           box.run("set_metronome", {"state": "on"}),
           box.run("add_eq_band", {"track": "Gtr L", "band_type": "highpass"}),
           box.run("edit_action", {"action": "undo"})]
    return [(o["ok"], o.get("needs")) for o in out], mock.writes


def test_toolbox_over_spool_matches_toolbox_over_mock(spool):
    direct = MockReaperClient()
    expected, direct_writes = run_commands(direct, direct)
    resp = FakeResponder(spool)
    live = SpoolClient(spool, sleep=lambda s: resp.step())
    got, _ = run_commands(live, resp.mock)
    assert got == expected
    def named(mock):
        names = {x["guid"]: x["name"] for x in mock.get_state()["tracks"]}

        def sub(v):
            if isinstance(v, str):
                return names.get(v, v)
            if isinstance(v, (list, tuple)):
                return [sub(i) for i in v]
            if isinstance(v, dict):
                return {k: sub(i) for k, i in v.items()}
            return v
        return sub(mock.writes)
    assert named(resp.mock) == named(direct)
    strip = lambda ts: [{k: v for k, v in x.items() if k != "guid"} for x in ts]
    assert strip(resp.mock.get_state()["tracks"]) == strip(direct.get_state()["tracks"])


def test_require_project_refuses_other_project_and_sends_nothing(tmp_path):
    mock = MockReaperClient()
    r = FakeResponder(tmp_path, mock)
    name = mock.get_state()["project"]["name"]
    guarded = SpoolClient(tmp_path, require_project="voice-test")
    out = guarded.call("transport", {"action": "stop"})
    assert not out["ok"] and out["error"]["code"] == "wrong_project" and name in out["error"]["message"]
    assert not list((tmp_path / "in").glob("*")) and r.seen == []          # not even a read went out
    assert SpoolClient(tmp_path, require_project=name[:4]).project_problem() is None
    assert SpoolClient(tmp_path).project_problem() is None                  # opt-in: no guard, no check


def test_require_project_travels_with_the_request(tmp_path):
    mock = MockReaperClient()
    r = FakeResponder(tmp_path, mock)
    name = mock.get_state()["project"]["name"]
    c = SpoolClient(tmp_path, require_project=[name], timeout=0.2)
    import threading
    t = threading.Thread(target=lambda: (time.sleep(0.05), r.step()))
    t.start(); c.call("get_tempo", {}); t.join()
    assert r.seen and r.seen[-1]["require_project"] == [name]
