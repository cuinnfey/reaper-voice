"""STT benchmark, one model per process: python tests/bench_whisper.py MODEL [--out f.json]
Clips: say-synthesized phrases (owner vocabulary, 2 voices; cached in build/scratch/stt_clips), tests/fixtures/audio, logs/last_clip.wav.
Reports per phrase the text, exact match after normalize(), missing expected words, stt_ms median/p90, MLX peak memory."""
import argparse
import json
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from reaper_voice.audio_input.vad import trim  # noqa: E402
from reaper_voice.main import read_wav  # noqa: E402
from reaper_voice.reaper_bridge.mock import MockReaperClient  # noqa: E402
from reaper_voice.stt import transcribe  # noqa: E402
from reaper_voice.stt.normalize import normalize  # noqa: E402
from reaper_voice.stt.vocab import build_prompt  # noqa: E402

PHRASES = ["add a high pass on the kick tracks", "h e q", "pro q three", "la two a", "put an h e q on the snare", "add pro q three to the vocals",
           "put a la two a on the bass", "solo the kick", "mute the overheads", "make the vocals louder", "add a send from the keys to the reverb bus",
           "set the tempo to ninety five", "undo that", "turn the snare down three d b"]
VOICES = ["Samantha", "Daniel"]
ap = argparse.ArgumentParser()
ap.add_argument("model")
ap.add_argument("--out", default="")
a = ap.parse_args()
d = ROOT / "build" / "scratch" / "stt_clips"
d.mkdir(parents=True, exist_ok=True)
clips = []   # (label, expected or None, audio)
for v in VOICES:
    for i, p in enumerate(PHRASES):
        f = d / f"{v}_{i}.wav"
        if not f.exists():
            subprocess.run(["say", "-v", v, "-o", str(f), "--data-format=LEI16@16000", p], check=True)
        clips.append((f"{v}:{p}", p, read_wav(str(f))))
for f in sorted((ROOT / "tests/fixtures/audio").glob("*.wav")):
    clips.append((f"fixture:{f.stem}", None, read_wav(str(f))))
if (ROOT / "logs/last_clip.wav").exists():
    try:
        clips.append(("logs/last_clip", None, read_wav(str(ROOT / "logs/last_clip.wav"))))
    except ValueError as e:
        print("skip last_clip:", e)
prompt = build_prompt(MockReaperClient().get_state())
trim(clips[0][2])
t = time.perf_counter()
transcribe(clips[0][2], a.model, prompt)
cold = time.perf_counter() - t
import mlx.core as mx  # noqa: E402
mx.reset_peak_memory()
words = lambda s: re.findall(r"[a-z0-9]+", normalize(s).lower())  # noqa: E731
rows, allms = [], []
for label, exp, audio in clips:
    c = trim(audio)
    ms = []
    for _ in range(3):
        t = time.perf_counter()
        txt = transcribe(c, a.model, prompt)
        ms.append((time.perf_counter() - t) * 1000)
    allms += ms
    row = {"clip": label, "text": txt, "ms": round(statistics.median(ms))}
    if exp:
        w, e = words(txt), words(exp)
        row["exact"] = w == e
        row["missing"] = [x for x in e if x not in w]
    rows.append(row)
    print(row, flush=True)
sc = [r for r in rows if "exact" in r]
allms.sort()
summ = {"model": a.model, "cold_s": round(cold, 1), "n_scored": len(sc), "exact": sum(r["exact"] for r in sc),
        "with_missing_words": sum(bool(r["missing"]) for r in sc), "missing_total": sum(len(r["missing"]) for r in sc),
        "median_ms": int(statistics.median(allms)), "p90_ms": int(allms[int(len(allms) * 0.9) - 1]), "peak_mlx_mb": mx.get_peak_memory() // 2**20}
print(json.dumps(summ))
if a.out:
    Path(a.out).write_text(json.dumps({"summary": summ, "rows": rows}, indent=1))
