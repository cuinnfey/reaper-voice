import atexit
import os
import shutil
import tempfile
from pathlib import Path

# Tests never read or write the real ~/.reaper_voice: an example user config in a temp dir stands in for it.
# Set before any import that caches aliases or fx defaults.
_HOME = Path(tempfile.mkdtemp(prefix="rv_home_"))
shutil.copytree(Path(__file__).parent / "fixtures" / "user_config", _HOME, dirs_exist_ok=True)
os.environ["REAPER_VOICE_HOME"] = str(_HOME)
atexit.register(shutil.rmtree, _HOME, ignore_errors=True)

from datetime import date

import pytest

from reaper_voice.agent.tools import Toolbox
from reaper_voice.config import Settings
from reaper_voice.reaper_bridge.mock import MockReaperClient


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def mock():
    return MockReaperClient()


@pytest.fixture
def box(mock, clock, tmp_path):
    return Toolbox(mock, Settings(state_dir=str(tmp_path / "state"), gain_method="automation"), clock=clock, today=lambda: date(2026, 12, 17))


@pytest.fixture
def tracks(mock):
    return mock.get_state()["tracks"]


@pytest.fixture
def private_port(monkeypatch):
    """A free port for the bundled-Ollama tests: the real one (11435) is held by the owner's running voice loop."""
    import socket
    from reaper_voice import ollama_runtime as rt
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    monkeypatch.setattr(rt, "PORT", port)
    monkeypatch.setattr(rt, "HOST", f"http://127.0.0.1:{port}")
    return port
