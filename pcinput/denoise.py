"""GTCRN 降噪（用戶 12-07：『希望做降低噪音，令到聆聽語音嘅時候更加準確』）。

- 模型：sherpa-onnx 內置 GTCRN（models/gtcrn_simple.onnx，**535KB**，唔使
  新增任何依賴—sherpa_onnx 已係核心）。
- 接駁位：VAD 分段 **之後**、聲紋 gate / 認字 **之前**（on_segment 頂），
  聲紋 embedding 同 SenseVoice 都食到乾淨聲。
- 實測（本機 i5 四核，TTS 真人句＋白噪＋50Hz 哼聲，SNR −3.3dB）：
  降噪後 SNR **+9.1dB（+12.4dB）**、語音能量保留（0.0053→0.0058）；
  RTF=0.029（3 秒聲 0.088 秒處理完＝35 倍實時，四核完全無壓力）。
- lazy load（首次用先載，0.04 秒）；載入／處理任何意外 → 原樣放行，
  并永久標壊（唔會每次重試蝕時間）。
- GTCRN 幀延遲：輸出比輸入短 ~128 samples（8ms）—尾部用原段補回，
  保長度對齊（VAD 段頭尾本来就有余量）。
"""
from __future__ import annotations

import logging
import threading
from typing import Optional

import numpy as np

from pcinput.vad import MODELS_DIR

GTCRN_MODEL = MODELS_DIR / "gtcrn_simple.onnx"
SAMPLE_RATE = 16000
MIN_LEN = int(0.15 * SAMPLE_RATE)   # 太短嘅段：無Noise可減，唔過模型


class Denoiser:
    """thread-safe：得音頻 pipeline 一條線叫 clean()，但照用鎖防手滑。"""

    def __init__(self, logger: Optional[logging.Logger] = None):
        self.log = logger or logging.getLogger("pcinput")
        self._lock = threading.Lock()
        self._d = None
        self._broken = False

    def _ensure(self):
        if self._d is None:
            import sherpa_onnx as S

            mc = S.OfflineSpeechDenoiserModelConfig()
            mc.gtcrn.model = str(GTCRN_MODEL)
            mc.num_threads = 2
            mc.provider = "cpu"
            self._d = S.OfflineSpeechDenoiser(S.OfflineSpeechDenoiserConfig(mc))
            self.log.info("降噪模型載入（GTCRN %d KB）",
                          GTCRN_MODEL.stat().st_size // 1024)
        return self._d

    def clean(self, samples: np.ndarray) -> np.ndarray:
        """float32 mono 16k → 降噪版；任何問題原段照走（寧冇降噪唔好冇聲）。"""
        if (self._broken or samples is None
                or len(samples) < MIN_LEN or not GTCRN_MODEL.exists()):
            return samples
        try:
            with self._lock:
                d = self._ensure()
                out = d.run(samples.tolist(), SAMPLE_RATE)
            y = np.asarray(out.samples, dtype=np.float32)
            if len(y) < len(samples) * 0.5:
                raise ValueError(f"降噪輸出異常短 {len(y)}/{len(samples)}")
            if len(y) < len(samples):        # 幀延遲補尾
                y = np.concatenate([y, samples[len(y):]])
            return y[:len(samples)]
        except Exception as e:  # noqa: BLE001
            self._broken = True
            self.log.warning("降噪失效（往後原樣放行）：%s", e)
            return samples
