"""llm_backend = "auto": system Ollama first, then the Ollama inside the app (a child we stop), then MLX."""
import os
import stat
import sys
import textwrap
import time
from types import SimpleNamespace

import pytest

from reaper_voice import ollama_runtime as rt

FAKE = textwrap.dedent('''\
    #!{py}
    # stands in for `ollama serve`: answers /api/version and /api/tags on $OLLAMA_HOST (the port the code under test chose)
    import json, os, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({{"version": "0", "models": [{{"name": "qwen2.5:3b-instruct"}}]}}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    if sys.argv[1:] == ["serve"]:
        HTTPServer(("127.0.0.1", int(os.environ["OLLAMA_HOST"].rsplit(":", 1)[1])), H).serve_forever()
''')


def cfg(backend="auto"):
    return SimpleNamespace(llm_backend=backend, llm_model="qwen2.5:3b-instruct", ollama_host="http://localhost:11434")


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("REAPER_VOICE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("REAPER_VOICE_OLLAMA_BIN", "/nonexistent/ollama")    # never find the real one
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "no-user-models"))
    rt.stop()
    yield
    rt.stop()


def test_other_backends_are_left_alone():
    c = cfg("ollama")
    rt.resolve(c)
    assert c.llm_backend == "ollama"


def test_system_ollama_wins_and_nothing_is_started(monkeypatch):
    monkeypatch.setattr(rt, "has_model", lambda host, m, timeout=1.5: host == rt.SYSTEM_HOST)
    monkeypatch.setattr(rt, "start", lambda *a: pytest.fail("must not start the bundled server"))
    c = cfg()
    rt.resolve(c)
    assert (c.llm_backend, c.ollama_host) == ("ollama", rt.SYSTEM_HOST)


def test_no_bundled_binary_falls_back_to_mlx():
    c = cfg()
    rt.resolve(c)
    assert c.llm_backend == "mlx" and "slower built-in model" in rt.note


def test_bundled_server_starts_is_used_and_stopped(tmp_path, monkeypatch, private_port):
    binary = tmp_path / "ollama"
    binary.write_text(FAKE.format(py=sys.executable))
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("REAPER_VOICE_OLLAMA_BIN", str(binary))
    monkeypatch.setattr(rt, "SYSTEM_HOST", "http://127.0.0.1:9")          # no system Ollama
    c = cfg()
    rt.resolve(c)
    assert (c.llm_backend, c.ollama_host) == ("ollama", rt.HOST)
    pid = rt._child.pid
    assert (tmp_path / "home" / "ollama.pid").read_text() == str(pid)
    rt.stop()
    time.sleep(0.2)
    with pytest.raises(OSError):
        os.kill(pid, 0)
    assert not (tmp_path / "home" / "ollama.pid").exists()
    assert not rt._alive(rt.HOST)


def test_pulled_reads_the_manifest(tmp_path):
    assert not rt.pulled("qwen2.5:3b-instruct")
    m = rt.models_dir() / "manifests" / "registry.ollama.ai" / "library" / "qwen2.5"
    m.mkdir(parents=True)
    (m / "3b-instruct").write_text("{}")
    assert rt.pulled("qwen2.5:3b-instruct")


def test_setup_refuses_to_run_from_a_translocated_copy(monkeypatch):
    from reaper_voice.app import steps
    monkeypatch.setattr(steps, "ROOT", __import__("pathlib").Path("/private/var/folders/x/T/AppTranslocation/ABC/d/REAPER Voice.app/Contents/Resources/repo"))
    said = []
    res = steps.run_setup(lambda s, t: said.append(t), mic=False, download=False)
    assert res == {"Setup": steps.MOVE_FIRST} and said == [steps.MOVE_FIRST]


def test_private_port_is_11435_by_default():
    assert rt.PORT == 11435 and rt.HOST == "http://127.0.0.1:11435"
