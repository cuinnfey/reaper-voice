"""STT entry point: transcribe(audio, model, prompt) -> text, using mlx-whisper."""
from __future__ import annotations

import numpy as np

from .base import Transcriber

_cache: dict[str, Transcriber] = {}


def get_transcriber(model: str) -> Transcriber:
    if model not in _cache:
        _cache.clear()  # one model at a time (16 GB machine)
        from .mlx_whisper import MlxWhisperTranscriber
        _cache[model] = MlxWhisperTranscriber(model)
    return _cache[model]


def transcribe(audio: np.ndarray, model: str, prompt: str = "") -> str:
    return get_transcriber(model).transcribe(audio, prompt)
