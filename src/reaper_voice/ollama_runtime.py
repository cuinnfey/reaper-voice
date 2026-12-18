"""llm_backend = "auto" (the Mac app's default): use a system Ollama when it has the model, else run the Ollama that
ships inside the app as a child process on a private port, else fall back to in-process MLX.

The child is ours: it listens on 127.0.0.1:11435 (never 11434), keeps its models in <user dir>/models/ollama and
is stopped when the voice loop ends (stop() is called on every exit path, including os._exit and SIGTERM).
A system Ollama is never started, stopped or killed here.
"""
from __future__ import annotations

import atexit
import json
import os
import signal
import subprocess
import time
import urllib.request
from pathlib import Path

from .config import ROOT, user_dir

SYSTEM_HOST = "http://127.0.0.1:11434"
PORT = 11435
HOST = f"http://127.0.0.1:{PORT}"

_child: subprocess.Popen | None = None
note: str = ""          # what resolve() decided, in words for the HUD


def bundled_binary() -> Path | None:
    """<app>/Contents/Resources/ollama/ollama, or the file named by REAPER_VOICE_OLLAMA_BIN (tests), else None."""
    env = os.environ.get("REAPER_VOICE_OLLAMA_BIN")
    if env:
        return Path(env) if Path(env).is_file() else None
    p = ROOT.parent / "ollama" / "ollama"          # ROOT = <app>/Contents/Resources/repo
    return p if p.is_file() else None


def models_dir() -> Path:
    """Where the app's Ollama keeps its models. Env REAPER_VOICE_OLLAMA_MODELS replaces it (tests that use a temp home)."""
    if os.environ.get("REAPER_VOICE_OLLAMA_MODELS"):
        return Path(os.environ["REAPER_VOICE_OLLAMA_MODELS"])
    return user_dir() / "models" / "ollama"


def has_model(host: str, model: str, timeout: float = 1.5) -> bool:
    """True when the server at `host` answers and lists `model`. Never raises."""
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=timeout) as r:
            tags = [m["name"] for m in json.load(r).get("models", [])]
    except Exception:  # noqa: BLE001 - not running, not ours, bad answer: all "no"
        return False
    return any(t == model or t.split(":")[0] == model for t in tags)


def pulled(model: str) -> bool:
    """True when the app's own models folder holds `model` (a manifest file; the server need not run)."""
    name, _, tag = model.partition(":")
    return (models_dir() / "manifests" / "registry.ollama.ai" / "library" / name / (tag or "latest")).is_file()


def _alive(host: str, timeout: float = 1.0) -> bool:
    try:
        urllib.request.urlopen(host + "/api/version", timeout=timeout).close()
        return True
    except Exception:  # noqa: BLE001
        return False


def _pidfile() -> Path:
    return user_dir() / "ollama.pid"


def _kill_stale() -> None:
    """A bundled server left behind by a loop that was killed with SIGKILL. Only a pid we wrote, and only while its command
    line is still the bundled binary: a recycled pid is never touched."""
    try:
        pid = int(_pidfile().read_text().strip())
        cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
        if "ollama" in cmd and "serve" in cmd:
            os.kill(pid, signal.SIGTERM)
            time.sleep(0.5)
    except (OSError, ValueError):
        pass
    _pidfile().unlink(missing_ok=True)


def start(wait_s: float = 20.0) -> str | None:
    """Start the bundled server. Returns its host, or None (and `note` says why). Safe to call twice."""
    global _child, note
    if _child is not None and _child.poll() is None and _alive(HOST):
        return HOST
    binary = bundled_binary()
    if binary is None:
        note = "no bundled Ollama in this install"
        return None
    _kill_stale()
    if _alive(HOST):                       # something else owns the port: do not touch it, do not use it
        note = f"port {PORT} is taken by another program"
        return None
    models_dir().mkdir(parents=True, exist_ok=True)
    (user_dir() / "logs").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, OLLAMA_HOST=f"127.0.0.1:{PORT}", OLLAMA_MODELS=str(models_dir()), OLLAMA_KEEP_ALIVE="30m",
               OLLAMA_NOPRUNE="1")
    log = open(user_dir() / "logs" / "ollama.log", "ab")
    try:
        _child = subprocess.Popen([str(binary), "serve"], env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                                  start_new_session=True)   # own session: a Ctrl-C in a terminal does not skip our cleanup
    except OSError as e:
        note = f"bundled Ollama did not start: {e}"
        return None
    finally:
        log.close()
    _pidfile().write_text(str(_child.pid))
    end = time.time() + wait_s
    while time.time() < end:
        if _child.poll() is not None:
            note = f"bundled Ollama exited with code {_child.returncode} (see logs/ollama.log)"
            _pidfile().unlink(missing_ok=True)
            return None
        if _alive(HOST):
            return HOST
        time.sleep(0.2)
    stop()
    note = "bundled Ollama did not answer in time (see logs/ollama.log)"
    return None


def stop() -> None:
    """Stop the child we started. No-op when we started none (a system Ollama is never ours)."""
    global _child
    c, _child = _child, None
    if c is None:
        return
    if c.poll() is None:
        c.terminate()
        try:
            c.wait(timeout=5)
        except subprocess.TimeoutExpired:
            c.kill()
            c.wait(timeout=5)
    _pidfile().unlink(missing_ok=True)


atexit.register(stop)


def resolve(cfg) -> None:
    """Turn llm_backend "auto" into "ollama" (system or bundled host) or "mlx". Other values are left alone."""
    global note
    if cfg.llm_backend != "auto":
        return
    if has_model(SYSTEM_HOST, cfg.llm_model):
        cfg.llm_backend, cfg.ollama_host, note = "ollama", SYSTEM_HOST, "Using the Ollama already running on this Mac."
        return
    host = start()
    if host and has_model(host, cfg.llm_model):
        cfg.llm_backend, cfg.ollama_host, note = "ollama", host, "Using the Ollama inside the app."
        return
    why = note if not host else f"model {cfg.llm_model} is not downloaded for the app's Ollama"
    if host:
        stop()
    cfg.llm_backend, note = "mlx", f"Ollama is not available ({why}). Using the slower built-in model."


def pull(model: str, progress, host: str | None = None) -> None:
    """Pull `model` through the server at `host` (default: the bundled one, started if needed). Resumes by itself:
    Ollama keeps partial blobs. progress(done_bytes, total_bytes) is called as data arrives."""
    host = host or start()
    if not host:
        raise RuntimeError(note or "no Ollama to download with")
    req = urllib.request.Request(host + "/api/pull", json.dumps({"model": model}).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        for line in r:
            d = json.loads(line)
            if d.get("error"):
                raise RuntimeError(d["error"])
            if d.get("total"):
                progress(d.get("completed", 0), d["total"])


def warm(cfg) -> None:
    """Load the model into memory (an empty generate with keep_alive). Never raises."""
    try:
        req = urllib.request.Request(cfg.ollama_host.rstrip("/") + "/api/generate",
                                     json.dumps({"model": cfg.llm_model, "keep_alive": cfg.llm_keep_alive}).encode(),
                                     {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=120).close()
    except Exception:  # noqa: BLE001 - the first real command loads it instead
        pass
