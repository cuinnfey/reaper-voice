"""Warm-latency benchmark: python tests/bench_stt.py [model ...]. One model is loaded at a time."""
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from reaper_voice.audio_input.vad import trim  # noqa: E402
from reaper_voice.main import read_wav  # noqa: E402
from reaper_voice.reaper_bridge.mock import MockReaperClient  # noqa: E402
from reaper_voice.stt import transcribe  # noqa: E402
from reaper_voice.stt.vocab import build_prompt  # noqa: E402

AUDIO = Path(__file__).parent / "fixtures" / "audio"
models = sys.argv[1:] or ["mlx-community/whisper-small.en-mlx"]
prompt = build_prompt(MockReaperClient().get_state())
clips = {p.stem: read_wav(str(p)) for p in sorted(AUDIO.glob("*.wav"))}
trim(clips["play"])  # load VAD
for m in models:
    t = time.perf_counter()
    transcribe(clips["play"], m, prompt)
    print(f"\n{m}: cold load+first {time.perf_counter() - t:.1f}s")
    for name, a in clips.items():
        v0 = time.perf_counter()
        c = trim(a)
        vad_ms = (time.perf_counter() - v0) * 1000
        ms, text = [], ""
        for _ in range(5):
            t = time.perf_counter()
            text = transcribe(c, m, prompt)
            ms.append((time.perf_counter() - t) * 1000)
        print(f"  {name:10s} clip {len(c)/16000:.1f}s vad_ms {vad_ms:5.0f} stt_ms median {statistics.median(ms):5.0f}  {text!r}")
