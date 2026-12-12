"""辨識後端：出货用 SenseVoiceSmall int8（sherpa-onnx，離線、識廣東話）。

faster-whisper large-v3 只做開發機質素對照（Spec §4），唔出貨。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np
import sherpa_onnx

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
SENSEVOICE_DIR = MODELS_DIR / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"


@dataclass
class Transcription:
    text: str


class Transcriber(Protocol):
    def transcribe(self, samples: np.ndarray, sr: int = 16000) -> Transcription: ...


class _SenseVoiceBackend:
    def __init__(self, recognizer: sherpa_onnx.OfflineRecognizer):
        self._rec = recognizer

    def transcribe(self, samples: np.ndarray, sr: int = 16000) -> Transcription:
        stream = self._rec.create_stream()
        stream.accept_waveform(sr, samples)
        self._rec.decode_stream(stream)
        return Transcription(text=stream.result.text.strip())


def load_sensevoice(
    model_dir: Path = SENSEVOICE_DIR, num_threads: int = 4, language: str = "auto"
) -> Transcriber:
    """載入 SenseVoice int8。sample_rate 固定 16000（sherpa 要求）。"""
    rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(model_dir / "model.int8.onnx"),
        tokens=str(model_dir / "tokens.txt"),
        num_threads=num_threads,
        sample_rate=16000,
        feature_dim=80,
        language=language,
        use_itn=True,
        debug=False,
    )
    return _SenseVoiceBackend(rec)
