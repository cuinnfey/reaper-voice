"""reaper-voice --selftest [--llm] [--stt]: checks that the installed copy (the Mac app or a developer venv) can run.

Default: every library imports, the VAD model runs, the fast path runs on the mock REAPER, the mic list reads.
--llm loads the configured language model (Ollama, the app's Ollama, or MLX) and runs one command through the agent; --stt loads Whisper and transcribes one
second of silence. Load one at a time on a 16 GB Mac (do not pass both unless you have the memory).
Exit code 0 = all checks passed.
"""
from __future__ import annotations

import importlib
import sys
import time

LIBS = ["numpy", "scipy", "onnxruntime", "sounddevice", "soundfile", "mlx.core", "mlx_lm", "mlx_whisper", "strands",
        "rapidfuzz", "pynput", "mido", "tkinter"]


def _check(name, fn, results):
    t = time.perf_counter()
    try:
        detail = fn() or ""
        ok = True
    except Exception as e:  # noqa: BLE001 - the point is to report any failure
        ok, detail = False, f"{type(e).__name__}: {e}"
    results.append(ok)
    print(f"[{'ok' if ok else 'FAIL'}] {name} ({time.perf_counter() - t:.1f}s) {detail}", flush=True)


def run(llm: bool = False, stt: bool = False) -> int:
    import numpy as np
    from .config import load_settings
    results: list[bool] = []
    print(f"python {sys.version.split()[0]} at {sys.executable}")

    for lib in LIBS:
        _check(f"import {lib}", lambda lib=lib: importlib.import_module(lib) and "", results)

    def vad():
        from .audio_input import vad as v
        n = 16000
        tone = (0.3 * np.sin(2 * np.pi * 220 * np.arange(n) / 16000)).astype("float32")
        probs = v.speech_probs(np.concatenate([np.zeros(n, "float32"), tone, np.zeros(n, "float32")]))
        return f"{len(probs)} frames, max prob {max(probs):.2f}"
    _check("VAD (onnxruntime, no torch)", vad, results)

    def torch_absent():
        if importlib.util.find_spec("torch") is not None:
            return "torch is installed (not needed)"
    _check("torch not required", torch_absent, results)

    cfg = load_settings()
    cfg.state_dir = __import__("tempfile").mkdtemp()

    def fast():
        from .agent.tools import Toolbox
        from .main import handle
        from .reaper_bridge.mock import MockReaperClient
        reply, _ = handle("mute the drums", Toolbox(MockReaperClient(), cfg), None)
        return reply
    _check("fast path on the mock project", fast, results)

    def mic():
        import sounddevice as sd
        ins = [d["name"] for d in sd.query_devices() if d["max_input_channels"] > 0]
        if not ins:
            raise RuntimeError("no input device")
        return f"{len(ins)} input device(s): {ins[0]}"
    _check("microphone list", mic, results)

    if stt:
        def whisper():
            from . import models
            from .stt.mlx_whisper import MlxWhisperTranscriber
            if not models.available(cfg.whisper_model):
                raise RuntimeError(f"{cfg.whisper_model} is not downloaded")
            t = MlxWhisperTranscriber(models.resolve(cfg.whisper_model))
            t.warm()
            return repr(t.transcribe(np.zeros(16000, "float32")))
        _check("Whisper loads and runs", whisper, results)

    if llm:
        def agent():
            from .agent.reaper_agent import build_agent, llm_status
            from .agent.tools import Toolbox
            from .reaper_bridge.mock import MockReaperClient
            if cfg.llm_backend not in ("auto", "ollama"):
                cfg.llm_backend = "mlx"                # "mlx" stays MLX; "auto" and "ollama" go through llm_status
            ok, why = llm_status(cfg)
            if not ok:
                raise RuntimeError(why)
            box = Toolbox(MockReaperClient(), cfg)
            a = build_agent(box, cfg)
            if cfg.llm_backend == "mlx":
                a.agent.model.warm()
            else:
                from . import ollama_runtime
                ollama_runtime.warm(cfg)
            t = time.perf_counter()
            reply = str(a("make the overheads mono")).strip()
            return f"[{cfg.llm_backend} @ {cfg.ollama_host if cfg.llm_backend == 'ollama' else 'in process'}] {time.perf_counter() - t:.1f}s, tools {[c[0] for c in box.calls]}, reply {reply!r}"
        _check("LLM loads and calls a tool", agent, results)

    print("SELFTEST", "PASSED" if all(results) else "FAILED")
    return 0 if all(results) else 1
