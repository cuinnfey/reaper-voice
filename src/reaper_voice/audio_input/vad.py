"""Silero VAD used to trim silence off a PTT clip. It never gates the mic."""
from __future__ import annotations

import numpy as np

SR = 16000
_model = None


def _get_model():
    global _model
    if _model is None:
        from silero_vad import load_silero_vad
        _model = load_silero_vad(onnx=True)
    return _model


def trim(audio: np.ndarray, sr: int = SR, pad_ms: int = 150, threshold: float = 0.5) -> np.ndarray:
    """Return audio from first to last speech (plus padding). Empty array if no speech."""
    if len(audio) == 0:
        return audio
    import torch
    from silero_vad import get_speech_timestamps
    ts = get_speech_timestamps(torch.from_numpy(np.ascontiguousarray(audio)), _get_model(),
                               sampling_rate=sr, threshold=threshold)
    if not ts:
        return audio[:0]
    pad = int(sr * pad_ms / 1000)
    return audio[max(0, ts[0]["start"] - pad): min(len(audio), ts[-1]["end"] + pad)]
