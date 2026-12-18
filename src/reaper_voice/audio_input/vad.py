"""Silero VAD used to trim silence off a PTT clip. It never gates the mic.

Runs the Silero ONNX model (data/silero_vad.onnx, MIT licence) with onnxruntime and numpy only, no torch.
The speech/silence logic is the same as silero_vad.get_speech_timestamps with its defaults, minus the
max-speech-length splitting (a PTT clip is at most max_record_s long and is never split).
"""
from __future__ import annotations

import numpy as np

from ..config import data_dir

SR = 16000
WIN = 512        # samples per model step at 16 kHz
CTX = 64         # samples of the previous window the model wants in front of each step
_session = None


def _get_session():
    global _session
    if _session is None:
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = opts.intra_op_num_threads = 1
        _session = ort.InferenceSession(str(data_dir() / "silero_vad.onnx"), sess_options=opts,
                                        providers=["CPUExecutionProvider"])
    return _session


def speech_probs(audio: np.ndarray) -> list[float]:
    """One speech probability per 512-sample window (the last window is zero padded)."""
    sess = _get_session()
    state = np.zeros((2, 1, 128), np.float32)
    ctx = np.zeros((1, CTX), np.float32)
    sr = np.array(SR, dtype=np.int64)
    out = []
    for i in range(0, len(audio), WIN):
        chunk = audio[i:i + WIN]
        if len(chunk) < WIN:
            chunk = np.pad(chunk, (0, WIN - len(chunk)))
        x = np.concatenate([ctx, chunk[None, :].astype(np.float32, copy=False)], axis=1)
        prob, state = sess.run(None, {"input": x, "state": state, "sr": sr})
        ctx = x[:, -CTX:]
        out.append(float(prob.reshape(-1)[0]))
    return out


def speech_timestamps(probs: list[float], n: int, threshold: float = 0.5, min_speech_ms: int = 250,
                      min_silence_ms: int = 100, pad_ms: int = 30) -> list[dict]:
    """[{start, end}] in samples, from window probabilities. n = number of samples in the clip."""
    min_speech = SR * min_speech_ms / 1000
    pad = SR * pad_ms / 1000
    min_silence = SR * min_silence_ms / 1000
    neg = max(threshold - 0.15, 0.01)
    speeches: list[dict] = []
    cur: dict = {}
    triggered, temp_end = False, 0
    for i, p in enumerate(probs):
        pos = WIN * i
        if p >= threshold and temp_end:
            temp_end = 0
        if p >= threshold and not triggered:
            triggered, cur = True, {"start": pos}
            continue
        if p < neg and triggered:
            temp_end = temp_end or pos
            if pos - temp_end < min_silence:
                continue
            cur["end"] = temp_end
            if cur["end"] - cur["start"] > min_speech:
                speeches.append(cur)
            cur, temp_end, triggered = {}, 0, False
    if cur and n - cur["start"] > min_speech:
        cur["end"] = n
        speeches.append(cur)
    for i, s in enumerate(speeches):
        if i == 0:
            s["start"] = int(max(0, s["start"] - pad))
        if i != len(speeches) - 1:
            gap = speeches[i + 1]["start"] - s["end"]
            if gap < 2 * pad:
                s["end"] += int(gap // 2)
                speeches[i + 1]["start"] = int(max(0, speeches[i + 1]["start"] - gap // 2))
            else:
                s["end"] = int(min(n, s["end"] + pad))
                speeches[i + 1]["start"] = int(max(0, speeches[i + 1]["start"] - pad))
        else:
            s["end"] = int(min(n, s["end"] + pad))
    return speeches


def trim(audio: np.ndarray, sr: int = SR, pad_ms: int = 150, threshold: float = 0.5) -> np.ndarray:
    """Return audio from first to last speech (plus padding). Empty array if no speech."""
    if len(audio) == 0:
        return audio
    audio = np.ascontiguousarray(audio, dtype=np.float32)
    ts = speech_timestamps(speech_probs(audio), len(audio), threshold)
    if not ts:
        return audio[:0]
    pad = int(sr * pad_ms / 1000)
    return audio[max(0, ts[0]["start"] - pad): min(len(audio), ts[-1]["end"] + pad)]
