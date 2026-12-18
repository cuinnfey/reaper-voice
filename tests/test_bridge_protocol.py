import json
import logging

from reaper_voice.agent.reaper_agent import LLM_HIDDEN, USER_ONLY, strands_tools
from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings, load_settings
from reaper_voice.main import handle
from reaper_voice.reaper_bridge import protocol
from reaper_voice.reaper_bridge.client import BridgeOffline, make_client
from reaper_voice.reaper_bridge.dry_run import DryRunClient
from reaper_voice.reaper_bridge.mock import MockReaperClient
from reaper_voice.timing import StageTimer


def test_validate():
    assert protocol.validate("nope", {})["error"]["code"] == "unknown_op"
    assert protocol.validate("transport", {})["error"]["code"] == "bad_args"
    assert protocol.validate("transport", {"action": "play"}) is None
    assert protocol.Request(op="transport", args={"action": "play"}).id


def test_every_tool_op_exists_in_mock():
    m = MockReaperClient()
    for op, (_, read) in protocol.OPS.items():
        assert read or hasattr(m, f"_op_{op}"), op


def test_dry_run_never_writes():
    inner = MockReaperClient()
    c = DryRunClient(inner)
    box = Toolbox(c, Settings())
    r = box.run("set_track_state", {"track": "Keys", "state": "mute"})
    assert r["ok"] and inner.writes == [] and c.would[0][0] == "set_track_state"
    assert not next(t for t in inner.get_state()["tracks"] if t["name"] == "Keys")["muted"]
    assert c.call("get_state", {})["ok"]  # reads pass through


def test_dry_run_env_and_live_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("REAPER_VOICE_SPOOL_DIR", str(tmp_path / "no_spool"))   # no bridge running here
    s = load_settings(env={"REAPER_DRY_RUN": "1"})
    assert s.dry_run and isinstance(make_client(s), DryRunClient)
    try:
        make_client(load_settings(env={}))
        raise AssertionError("expected BridgeOffline")
    except BridgeOffline:
        pass


def test_config_env_override_and_defaults():
    s = load_settings(env={"REAPER_VOICE_LLM_MODEL": "qwen2.5:7b-instruct", "REAPER_VOICE_BIG_MOVE_DB": "3"})
    assert s.llm_model == "qwen2.5:7b-instruct" and s.big_move_db == 3.0
    d = load_settings(env={})
    assert d.llm_model == "qwen2.5:3b-instruct" and d.hpf_default_hz == 80 and d.hpf_slope_db_oct == 12
    assert d.date_format == "%Y-%m-%d" and "whisper-small.en" in d.whisper_model


def test_timing_log_has_all_six_stages(caplog):
    t = StageTimer()
    with t.stage("route"):
        pass
    with caplog.at_level(logging.INFO, logger="reaper_voice.timing"):
        t.log(path="fast")
    rec = json.loads(caplog.records[-1].message)
    assert {"vad_ms", "stt_ms", "route_ms", "llm_ms", "reaper_ms", "total_ms"} <= set(rec)


def test_handle_logs_reaper_time(caplog):
    box = Toolbox(MockReaperClient(), Settings())
    with caplog.at_level(logging.INFO, logger="reaper_voice.timing"):
        reply, rec = handle("play", box)
    assert reply == "play done." and rec["path"] == "fast" and rec["total_ms"] >= rec["route_ms"]


def test_strands_tool_specs_build(box):
    tools = strands_tools(box)
    assert len(tools) == len(Toolbox.TOOL_NAMES) - len(LLM_HIDDEN)
    assert not {t.tool_name for t in tools} & set(USER_ONLY)  # the LLM cannot confirm for the user
    spec = {t.tool_name: t.tool_spec for t in tools}
    props = spec["set_track_volume_db"]["inputSchema"]["json"]["properties"]
    assert set(props) == {"track", "db", "mode"}
    assert spec["set_metronome"]["inputSchema"]["json"]["properties"]["state"]["enum"] == ["on", "off", "toggle"]


def test_strands_tool_call_goes_through_toolbox(box, mock):
    t = next(t for t in strands_tools(box) if t.tool_name == "set_track_state")
    assert t(track="Keys", state="mute")["ok"]
    assert box.calls[-1][0] == "set_track_state"
