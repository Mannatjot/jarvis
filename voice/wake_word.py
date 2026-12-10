"""'Hey Jarvis' detection with openWakeWord (ONNX, CPU, about 2 ms per 80 ms chunk),
and Silero voice-activity detection for knowing when you start and stop talking."""

from __future__ import annotations

from pathlib import Path

import numpy as np


class WakeWord:
    def __init__(self, model_dir: Path, model_name: str = "hey_jarvis_v0.1"):
        from openwakeword.model import Model
        path = model_dir / f"{model_name}.onnx"
        if not path.exists():
            raise FileNotFoundError(f"Wake word model not found: {path}")
        self._model = Model(wakeword_models=[str(path)], inference_framework="onnx",
                            melspec_model_path=str(model_dir / "melspectrogram.onnx"),
                            embedding_model_path=str(model_dir / "embedding_model.onnx"))

    def score(self, chunk: np.ndarray) -> float:
        """Feed one 80 ms chunk (1280 int16 samples); returns 0..1."""
        return float(max(self._model.predict(chunk).values()))

    def reset(self) -> None:
        """Forget buffered audio, so one 'Hey Jarvis' doesn't trigger twice."""
        self._model.reset()


class VoiceActivity:
    def __init__(self, model_dir: Path):
        from openwakeword.vad import VAD
        path = model_dir / "silero_vad.onnx"
        if not path.exists():
            raise FileNotFoundError(f"Voice activity model not found: {path}")
        self._vad = VAD(model_path=str(path))

    def prob(self, chunk: np.ndarray) -> float:
        """Probability that this 80 ms chunk contains speech."""
        return float(self._vad.predict(chunk, frame_size=640))

    def reset(self) -> None:
        self._vad.reset_states()
