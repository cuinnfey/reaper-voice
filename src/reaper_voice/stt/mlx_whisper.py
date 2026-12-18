"""mlx-whisper transcriber. Weights load on first use and stay loaded (mlx-whisper caches them)."""
from __future__ import annotations

import numpy as np


class MlxWhisperTranscriber:
    def __init__(self, model: str, language: str | None = "en"):
        from .. import models
        self.model, self.language = models.resolve(model), language

    def warm(self) -> None:
        """Load weights now (0.5 s of silence) so the first real command is not slow."""
        import mlx_whisper
        mlx_whisper.transcribe(np.zeros(8000, np.float32), path_or_hf_repo=self.model,
                               language=self.language, verbose=None)

    def transcribe(self, audio: np.ndarray, prompt: str = "") -> str:
        if len(audio) < 1600:  # under 0.1 s
            return ""
        import mlx_whisper  # absolute import: the top-level package, not this module
        r = mlx_whisper.transcribe(
            audio.astype(np.float32, copy=False), path_or_hf_repo=self.model,
            language=self.language, initial_prompt=prompt or None,
            condition_on_previous_text=False, temperature=0.0, verbose=None,
            no_speech_threshold=0.6)
        return r["text"].strip()
