"""分段：silero VAD（sherpa-onnx 包）→ 逐句 Segment。

規則：trailing silence ≥ end_silence_s 判句完；短过 min_len_s 嘅段直接丟（噪音／咳）。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import sherpa_onnx

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
VAD_MODEL_PATH = MODELS_DIR / "silero_vad.onnx"


@dataclass
class Segment:
    start_s: float
    end_s: float
    samples: np.ndarray


class SentenceSegmenter:
    def __init__(
        self,
        model_path: Path = VAD_MODEL_PATH,
        threshold: float = 0.5,
        end_silence_s: float = 0.6,
        min_len_s: float = 0.35,
        sample_rate: int = 16000,
        num_threads: int = 1,
    ):
        c = sherpa_onnx.VadModelConfig()
        c.silero_vad.model = str(model_path)
        c.silero_vad.threshold = threshold
        c.silero_vad.min_silence_duration = end_silence_s
        if hasattr(c.silero_vad, "min_speech_duration"):
            c.silero_vad.min_speech_duration = min_len_s
        if hasattr(c.silero_vad, "max_speech_duration"):
            # 連住講冇停顿都最多 6 秒切段（用戶：唔該一路講一路出字）
            c.silero_vad.max_speech_duration = 6.0
        c.sample_rate = sample_rate
        c.num_threads = num_threads
        self._vad = sherpa_onnx.VoiceActivityDetector(c, buffer_size_in_seconds=30)
        self._sr = sample_rate
        self._min_samples = int(min_len_s * sample_rate)

    def feed(self, chunk: np.ndarray) -> None:
        """入 512 樣本（16k）chunk；sherpa 要求 silero window = 512。"""
        self._vad.accept_waveform(np.ascontiguousarray(chunk, dtype=np.float32))

    def pop_segment(self) -> Segment | None:
        """有完成嘅句就返 Segment（过短嘅自動略過）；冇就返 None。"""
        while not self._vad.empty():
            front = self._vad.front
            # 一定要喺 pop() 之前攞 samples／start：front 係 live view，pop 之後會清空
            samples = np.asarray(front.samples, dtype=np.float32)
            start = front.start
            self._vad.pop()
            if len(samples) < self._min_samples:
                continue
            # sherpa SpeechSegment 淨係俵 start＋samples；end 要自己計
            return Segment(
                start_s=start / self._sr,
                end_s=(start + len(samples)) / self._sr,
                samples=samples,
            )
        return None

    def speech_active(self) -> bool:
        """而家係咪聽緊人講嘢（俵圓球 level／狀態用）。"""
        return bool(self._vad.is_speech_detected())

    def reset(self) -> None:
        self._vad.reset()
