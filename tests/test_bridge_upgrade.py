"""Bridge version checks and the installer: an old script in REAPER must produce a clear message, never a bare unknown_op."""
import json
import os

from reaper_voice.config import Settings
from reaper_voice.reaper_bridge import install, protocol
from reaper_voice.reaper_bridge.client import make_client
from reaper_voice.reaper_bridge.spool import SpoolClient
from test_spool_client import FakeResponder


def set_version(resp, version, loader=None):
    resp.bridge = {"version": version, **({"loader": {"loader": loader, "reloads": 1}} if loader else {})}

    def write_state():
        st = resp.mock.get_state()
        st["bridge"] = resp.bridge
        tmp = resp.dir / "state.json.tmp"
        tmp.write_text(json.dumps({"ts": resp.clock(), "state": st}))
        os.replace(tmp, resp.dir / "state.json")
    resp.write_state = write_state
    write_state()


def test_unknown_op_becomes_a_version_message(tmp_path):
    resp = FakeResponder(tmp_path / "spool")
    set_version(resp, "0.1.3-fix9")
    resp.fail_with = {"code": "unknown_op", "message": "unknown op 'shift_volume'"}
    c = SpoolClient(tmp_path / "spool", sleep=lambda s: resp.step())
    e = c.call("shift_volume", {"tracks": []})["error"]
    assert e["code"] == "bridge_outdated"
    assert "0.1.3-fix9" in e["message"] and protocol.EXPECTED_BRIDGE_VERSION in e["message"] and "shift_volume" in e["message"]
    assert "quit REAPER completely" in e["message"] and "reaper_bridge.install" in e["message"]     # old script: one restart needed


def test_a_running_loader_needs_no_restart(tmp_path):
    resp = FakeResponder(tmp_path / "spool")
    set_version(resp, "0.3.0-batch2a", loader="1")
    resp.fail_with = {"code": "unknown_op", "message": "unknown op 'x'"}
    c = SpoolClient(tmp_path / "spool", sleep=lambda s: resp.step())
    msg = c.call("transport", {"action": "play"})["error"]["message"]
    assert "reloads itself within 2 seconds" in msg and "Cmd+Q" not in msg


def test_version_problem(tmp_path):
    resp = FakeResponder(tmp_path / "spool")
    c = SpoolClient(tmp_path / "spool")
    set_version(resp, protocol.EXPECTED_BRIDGE_VERSION, loader="1")
    assert c.version_problem() is None
    set_version(resp, "0.2.0-batch1")
    assert "0.2.0-batch1" in c.version_problem()


def test_make_client_warns_on_old_bridge(tmp_path, monkeypatch, capsys):
    resp = FakeResponder(tmp_path / "spool")
    set_version(resp, "0.2.0-batch1")
    monkeypatch.setenv("REAPER_VOICE_SPOOL_DIR", str(tmp_path / "spool"))
    c = make_client(Settings())
    assert c.alive() and "[bridge version]" in capsys.readouterr().err


def fake_src(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    for n in install.FILES:
        (src / n).write_text(f"-- new {n}")
    return src


def test_install_copies_backs_up_and_is_idempotent(tmp_path):
    src, scripts = fake_src(tmp_path), tmp_path / "Scripts"
    scripts.mkdir()
    (scripts / install.FILES[0]).write_text("-- old loader")
    out = install.install(scripts, src, now=lambda f: "T1")
    assert any("old file kept as reaper_voice_bridge.lua.bak-T1" in o for o in out)
    assert (scripts / "reaper_voice_bridge.lua.bak-T1").read_text() == "-- old loader"
    assert (scripts / install.FILES[0]).read_text() == "-- new reaper_voice_bridge.lua" and (scripts / install.FILES[1]).exists()
    assert all("already up to date" in o for o in install.install(scripts, src))


def test_install_status_messages(tmp_path):
    c = SpoolClient(tmp_path / "spool")
    assert install.status(c)[0] == "offline"
    resp = FakeResponder(tmp_path / "spool")
    set_version(resp, "0.2.0-batch1")
    code, msg = install.status(c)
    assert code == "outdated_old" and "quit REAPER completely" in msg
    set_version(resp, "0.3.0-batch2a", loader="1")
    assert install.status(c)[0] == "outdated_loader"
    set_version(resp, protocol.EXPECTED_BRIDGE_VERSION, loader="1")
    assert install.status(c)[0] == "ok"


def test_install_main_waits_for_a_reload(tmp_path, monkeypatch, capsys):
    resp = FakeResponder(tmp_path / "spool")
    set_version(resp, "0.3.0-batch2a", loader="1")
    monkeypatch.setattr(install, "SRC", fake_src(tmp_path))
    monkeypatch.setattr(install, "install", lambda scripts, src=None, now=None: ["done"])
    ticks = []

    def sleep(s):                                    # the loader swaps the core on the second poll
        ticks.append(s)
        if len(ticks) == 2:
            set_version(resp, protocol.EXPECTED_BRIDGE_VERSION, loader="1")
    rc = install.main(["--scripts", str(tmp_path / "S")], client=SpoolClient(tmp_path / "spool"), sleep=sleep)
    assert rc == 0 and "Nothing more to do" in capsys.readouterr().out
    set_version(resp, "0.3.0-batch2a", loader="1")
    rc = install.main(["--scripts", str(tmp_path / "S")], client=SpoolClient(tmp_path / "spool"), sleep=lambda s: None, wait_s=1)
    assert rc == 1 and "did not pick up" in capsys.readouterr().out


def test_an_older_loader_core_still_counts_as_working(tmp_path):
    resp = FakeResponder(tmp_path / "spool")
    c = SpoolClient(tmp_path / "spool")
    set_version(resp, "0.4.0-batch2b", loader="1")
    assert c.version_problem() is None
    code, msg = install.status(c)
    assert code == "ok_older" and "works with this app" in msg
    assert install.main(["--check"], client=c) == 0
    set_version(resp, "0.4.0-batch2b")                              # same version without a loader is not fine
    assert c.version_problem() is not None
