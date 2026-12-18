"""The setup steps the Mac app runs. No GUI in here: the window (gui.py) and the tests (python -m reaper_voice.app --setup)
both call run_setup(). Each step reports through `say(step, text)` and `bar(fraction)`.

Env: REAPER_RESOURCE_PATH (REAPER's folder), REAPER_VOICE_HOME (user data), as everywhere else in the project.
"""
from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable

from .. import models, ollama_runtime
from ..config import ROOT, load_settings, user_dir
from ..setup import install_reaper, scan_plugins

Say = Callable[[str, str], None]
Bar = Callable[[float], None]

STEPS = ["REAPER scripts", "Speech model", "Language model", "Plugin scan", "Microphone"]


def app_path() -> Path | None:
    """The .app folder when running from the bundle (<app>/Contents/Resources/repo is ROOT), else None."""
    for p in ROOT.parents:
        if p.suffix == ".app":
            return p
    return None


def translocated() -> bool:
    """macOS runs a quarantined app that was not moved out of Downloads (or the dmg) from a random read-only copy
    (App Translocation). Paths written from there break the next day, so setup refuses to run."""
    return "/AppTranslocation/" in str(ROOT) or str(ROOT).startswith("/Volumes/")


MOVE_FIRST = ("Move REAPER Voice into your Applications folder first (drag it there in Finder), then open it from "
              "Applications. macOS runs it from a temporary copy until you do.")


def resource_path() -> Path:
    return install_reaper.resource_path()


def _capture(fn, *a) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*a)
    return buf.getvalue().strip()


def step_scripts(say: Say) -> None:
    """Copy the Lua scripts, register the actions, write repo_path (the toggle starts the loop from there)."""
    res = resource_path()
    say(STEPS[0], f"Copying scripts into {res}")
    out = _capture(install_reaper.main, ["install", "--resource", str(res)])
    (user_dir() / "app_path").write_text(f"{app_path() or ''}\n")
    say(STEPS[0], out.splitlines()[-1] if out else "done")
    if "REAPER is running" in out:
        say(STEPS[0], "REAPER is open, so its action list was not changed. Quit REAPER and run setup again, or follow the 3 clicks in the log.")


def step_model(name: str, repo: str, say: Say, bar: Bar) -> None:
    if models.is_local(repo):
        say(name, "already downloaded")
        bar(1.0)
        return
    say(name, f"Downloading {repo} (it continues where it stopped if you quit)")
    models.download(repo, lambda d, t: bar(d / t if t else 0.0))
    say(name, "downloaded")


def step_llm(say: Say, bar: Bar) -> None:
    """The language model (Ollama, qwen2.5:3b-instruct). Skipped when a system Ollama already has it. Otherwise it is pulled
    through the Ollama inside the app, which keeps partial downloads, so quitting and running setup again resumes."""
    name, cfg = STEPS[2], load_settings()
    if ollama_runtime.has_model(ollama_runtime.SYSTEM_HOST, cfg.llm_model):
        say(name, f"{cfg.llm_model} is already on this Mac's Ollama. Nothing to download.")
        bar(1.0)
        return
    host = ollama_runtime.start(model=cfg.llm_model)
    if host and ollama_runtime.has_model(host, cfg.llm_model):
        say(name, "already downloaded")
        bar(1.0)
        return
    say(name, f"Downloading {cfg.llm_model} (about 1.9 GB; it continues where it stopped if you quit)")
    try:
        ollama_runtime.pull(cfg.llm_model, lambda d, t: bar(d / t if t else 0.0), host)
    finally:
        ollama_runtime.stop()
    say(name, "downloaded")


def step_scan(say: Say) -> None:
    res = resource_path()
    say(STEPS[3], "Reading REAPER's plugin list")
    rc_out = io.StringIO()
    with contextlib.redirect_stdout(rc_out):
        rc = scan_plugins.main(["--resource", str(res)])
    say(STEPS[3], (rc_out.getvalue().strip().splitlines() or ["done"])[0] if rc == 0 else "REAPER has not scanned plugins yet. Open REAPER once, then run setup again.")


def step_mic(say: Say) -> str:
    """Open the microphone for a moment. The first time, macOS asks the user; the question names this app."""
    say(STEPS[4], "Asking for the microphone. Click Allow if macOS asks.")
    try:
        import sounddevice as sd
        with sd.InputStream(samplerate=16000, channels=1, blocksize=1600):
            sd.sleep(600)
        return "ok"
    except Exception as e:  # noqa: BLE001 - denied, no device, busy: all are "not yet"
        say(STEPS[4], f"Microphone not available yet ({e}). System Settings > Privacy & Security > Microphone.")
        return "denied"


def open_mic_settings() -> None:
    subprocess.run(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"], check=False)


def run_setup(say: Say, bar: Bar = lambda f: None, *, mic: bool = True, download: bool = True, fallback_model: bool = False) -> dict:
    """Run all steps. Returns {step: "ok" | message}. A failed step does not stop the others.
    fallback_model also downloads the in-process MLX model (about 2 GB), used only when Ollama cannot run."""
    if translocated():
        say("Setup", MOVE_FIRST)
        return {"Setup": MOVE_FIRST}
    cfg = load_settings()
    result: dict[str, str] = {}
    plan = [
        (STEPS[0], lambda: step_scripts(say)),
        (STEPS[3], lambda: step_scan(say)),
    ]
    if download:
        plan.insert(1, (STEPS[1], lambda: step_model(STEPS[1], cfg.whisper_model, say, bar)))
        plan.insert(2, (STEPS[2], lambda: step_llm(say, bar)))
        if fallback_model:
            plan.insert(3, ("Fallback model", lambda: step_model("Fallback model", cfg.mlx_model, say, bar)))
    if mic:
        plan.append((STEPS[4], lambda: step_mic(say)))
    for name, fn in plan:
        bar(0.0)
        try:
            r = fn()
            result[name] = "ok" if r in (None, "ok") else str(r)
        except Exception as e:  # noqa: BLE001 - shown to the user, setup goes on
            result[name] = f"{type(e).__name__}: {e}"
            say(name, f"Problem: {e}")
    return result


def uninstall(say: Say) -> None:
    """Remove what setup added to REAPER (the manifest lists it). Models and your own files stay."""
    res = resource_path()
    out = _capture(install_reaper.main, ["uninstall", "--resource", str(res), "--yes"])
    say("Uninstall", out.splitlines()[-1] if out else "done")


def running_state() -> dict:
    """What the status window shows."""
    home = user_dir()
    res = resource_path()
    alive = res / "Scripts" / install_reaper.SPOOL_NAME / "voice.alive"
    return {
        "scripts": (res / "Scripts" / "reaper_voice_toggle.lua").exists(),
        "speech_model": models.is_local(load_settings().whisper_model),
        "language_model": ollama_runtime.has_model(ollama_runtime.SYSTEM_HOST, load_settings().llm_model)
        or ollama_runtime.pulled(load_settings().llm_model),
        "loop_running": alive.exists() and (__import__("time").time() - alive.stat().st_mtime) < 5,
        "repo_path": (home / "repo_path").read_text().strip() if (home / "repo_path").exists() else "",
        "here": str(ROOT),
    }
