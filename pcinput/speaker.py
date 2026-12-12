r"""聲紋鎖定（speaker voice-lock）：VAD 分段之後、入 ASR 之前嘅說話人 gate.

- 模型：3dspeaker campplus（中英訓練，192 維 embedding，~28MB onnx，
  sherpa_onnx.SpeakerEmbeddingExtractor，CPU ~0.04s/段）。
- 登記（enroll）：開咗「聲紋鎖定」但未有檔 → 自動收集頭 8 段（照常出字，
  唔阻住用），湊滿即平均成 profile 存 %APPDATA%\VoxType\voiceprint.npz。
- 鎖定：max-cos(所有原型) < THRESHOLD → 呢段當唔係登記人，直接丢（唔入
  ASR、唔寫字）。多原型（登記段逐一留低）比對＝短句同人 score 大升、異人/
  電視照低，0.38 門檻可以兼穩（單平均 profile 做不到）。
- 通過嘅段對 nearest 原型做慢 EMA（alpha 0.03）跟聲線/咪高峰漂移；半信半疑
  段（>=THRESHOLD）先做慢 EMA drift；被拒段永遠唔更新檔；每次鎖定切換/重新登記都會 save。
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Optional

import numpy as np

from pcinput.vad import MODELS_DIR

VP_MODEL_PATH = (MODELS_DIR /
                 "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx")
SAMPLE_RATE = 16000
ENROLL_TARGET = 8       # 湊幾多段登記完成
MIN_DUR_S = 0.6         # 太短嘅段：唔 gate 唔登記（免得誤殺/污染）
# 多原型 gate（用戶 12-08 10:2x『聲紋鎖定鎖唔定聲音』實錄根因）：單一平均
# profile 對短句 cos 天然偏低（用家短句 0.32-0.42）—門檻降到 0.30 避誤殺就
# 放走咗電視旁白（01:42 log：兩段 YouTube 長句 cos>0.30 入咗字，仲 EMA 污染
# profile 越用越唔似）。正解：登記嘅 8 段向量全部留做原型，score 取最似嗰個
# （max），nearest 先做 drift—同人短句 max-cos 大升、異人/電視 max-cos 照低
# → 門檻可以升返 0.38 兼穩。
THRESHOLD = 0.38
EMA_ALPHA = 0.03
SHORT_MIN_S = 0.35   # <0.35 秒：連 embedding 都算唔准，直接放行
SHORT_THR = 0.30     # 0.35–0.6 秒短段用較寬門檻（短段 cos 普遍偏低，太嚴
                     # 會反鎖家用家自己嘅語氣詞；但唔再完全繞過鎖）
# （12-08 15:2x 改）淨係通過段（>=THRESHOLD）先 drift；被拒段完全唔更新——
# 舊設計連被拒段都拉檔＝電視旁白被拒幾次就俾吸幾次、cos 爬過门槛變合法。


class VoicePrint:
    """thread-safe：音頻線程做 process()；tray 線程做 start_enroll/save。
    Extractor lazy load—開機唔使載（未開鎖定就完全唔食 RAM）。"""

    def __init__(self, data_dir: Path, logger: Optional[logging.Logger] = None):
        self.path = Path(data_dir) / "voiceprint.npz"
        self.log = logger or logging.getLogger("pcinput")
        self._lock = threading.Lock()
        self._ext = None            # lazy SpeakerEmbeddingExtractor
        # 多原型：(k,192) 行已 normalize（登記收集嘅段逐一留低）
        self._protos: Optional[np.ndarray] = None
        self._collect: list = []
        self.enrolling = False
        self._passes = 0
        # 登記進度回調（main 接駁 EnrollDialog）：(已收, 目標, 完成?)
        self.on_progress = None
        self._load()

    @property
    def _profile(self) -> Optional[np.ndarray]:
        """平均原型（相容舊 code/測試/npz profile key）。"""
        if self._protos is None or len(self._protos) == 0:
            return None
        m = self._protos.mean(axis=0)
        n = float(np.linalg.norm(m))
        return (m / n).astype(np.float32) if n > 0 else None

    def cancel_enroll(self) -> None:
        with self._lock:
            self._collect = []
            self.enrolling = False

    # ---- 檔 ----
    def _load(self) -> None:
        try:
            if self.path.exists():
                with np.load(self.path) as z:
                    if "protos" in z:
                        p = z["protos"].astype(np.float32)
                    else:   # 舊單 profile 檔：升級做單原型
                        p = z["profile"].astype(np.float32)[None, :]
                    n = np.linalg.norm(p, axis=1, keepdims=True)
                    self._protos = np.where(n > 0, p / np.maximum(n, 1e-9), p)
        except Exception as e:  # noqa: BLE001
            self.log.warning("voiceprint.npz 讀失敗：%s", e)
            self._protos = None

    def save(self) -> None:
        try:
            with self._lock:
                if self._protos is None:
                    return
                self.path.parent.mkdir(parents=True, exist_ok=True)
                np.savez(self.path, profile=self._profile, protos=self._protos)
        except Exception as e:  # noqa: BLE001
            self.log.warning("voiceprint.npz save 失敗：%s", e)

    def has_profile(self) -> bool:
        with self._lock:
            return self._profile is not None

    # ---- 登記 ----
    def start_enroll(self) -> None:
        """重新登記（或首次自動登記）：舊 profile 照用嚟 gate，湊滿先換。"""
        with self._lock:
            self._collect = []
            self.enrolling = True
        self.log.info("聲紋登記開始：講嘢照常出字，湊满 %d 段完成", ENROLL_TARGET)

    def progress(self) -> str:
        with self._lock:
            if self.enrolling:
                return f"enrolling {len(self._collect)}/{ENROLL_TARGET}"
            return "locked" if self._profile is not None else "empty"

    def count(self) -> tuple[int, int]:
        """(已收段數, 目標) —波波顯示「聲紋 n/8」用（用戶 12-07 16:55：
        『我想鎖定聲紋嗰陣…喺個精靈球度有鎖定聲紋嘅 percentage』）。"""
        with self._lock:
            return (len(self._collect) if self.enrolling else 0,
                    ENROLL_TARGET)

    # ---- extractor lazy ----
    def _ensure_ext(self):
        if self._ext is None:
            import sherpa_onnx

            cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(VP_MODEL_PATH), num_threads=2)
            self._ext = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
            self.log.info("聲紋模型載入（dim=%d）", self._ext.dim)
        return self._ext

    def _embed(self, samples: np.ndarray) -> np.ndarray:
        ext = self._ensure_ext()
        st = ext.create_stream()
        st.accept_waveform(SAMPLE_RATE, np.ascontiguousarray(samples,
                                                              dtype=np.float32))
        while not ext.is_ready(st):
            pass
        e = np.asarray(ext.compute(st), dtype=np.float32)
        n = float(np.linalg.norm(e))
        return e / n if n > 0 else e

    # ---- gate ----
    def process(self, samples: np.ndarray) -> tuple[bool, float]:
        """回 (可唔可以入 ASR, cos)。太短/未登記 → (True, -1) 放行。

        （用戶 12-08 15:4x『接近嘅男仔聲照有輸出』）：
        - 舊版 <0.6 秒段完全繞過鎖＝其他人嘅短句「喂」「嗯」直接入字。而家
          0.35 秒起都 gate：0.35–0.6 秒用較寬松 SHORT_THR（短段 embedding
          本身唔準，太嚴會反鎖死用家自己嘅語氣詞）；>=0.6 秒正常 THRESHOLD
        - 每段 gate 都 log cos（通過定拒）＝收集用家本人 vs 近聲（例如同
          性男聲）嘅真實分佈，數據夠先做準化門檻，唔靠估
        """
        if samples is None or len(samples) < int(SHORT_MIN_S * SAMPLE_RATE):
            return True, -1.0
        n_samp = len(samples)
        if self.enrolling and n_samp < int(MIN_DUR_S * SAMPLE_RATE):
            # 登記唔收Too短段（dirty embedding 會污染檔），但照放行
            return True, -1.0
        if not self.enrolling and self._profile is None:
            # 冇嘅比（未登記、冇 profile）：唔載模型唔算 embedding（省 RAM/時間）
            return True, -1.0
        try:
            emb = self._embed(samples)
        except Exception as e:  # noqa: BLE001
            self.log.warning("聲紋 embedding 失敗（放行）：%s", e)
            return True, -1.0
        with self._lock:
            if self.enrolling:
                self._collect.append(emb)
                done = False
                if len(self._collect) >= ENROLL_TARGET:
                    # 「揀邊一段聲紋鎖」自動版（用戶 12-07 16:55 提議設定揀
                    # 表）：8 段互相對照—同其他段平均 cos 太低＝混入咗第二把
                    # 聲／雜聲，自動剔走；剩太多（<4 段）就全部照用（可能把聲
                    # 本身變化大，唔好反鎖死用家）。
                    seg = self._collect
                    keep = seg
                    if len(seg) >= 4:
                        e = np.stack(seg)
                        sim = e @ e.T
                        np.fill_diagonal(sim, -1.0)
                        avg = sim.mean(axis=1)
                        # 相對門檻（短段真 model cos 可以好低—1.4s 段互夾
                        # 得 0.05-0.3；絕對 0.35 會錯殺）：較.median 6 成以下
                        # 先當異類；起碼留 4 段，唔好反鎖死用家
                        thr = max(0.15, 0.6 * float(np.median(avg)))
                        k = avg >= thr
                        if int(k.sum()) >= 4:
                            keep = [x for x, kk in zip(seg, k) if kk]
                            if len(keep) < len(seg):
                                self.log.info(
                                    "聲紋登記：自動剔咗 %d 段唔夾嘅聲（用余 "
                                    "%d 段）", len(seg) - len(keep), len(keep))
                    prof = np.stack([x / max(float(np.linalg.norm(x)), 1e-9)
                                     for x in keep]).astype(np.float32)
                    if len(prof) > 0:
                        self._protos = prof
                        self.enrolling = False
                        self._collect = []
                        done = True
                        try:
                            self.path.parent.mkdir(parents=True, exist_ok=True)
                            np.savez(self.path, profile=self._profile,
                                     protos=self._protos)
                        except Exception as e:  # noqa: BLE001
                            self.log.warning("voiceprint save 失敗：%s", e)
                        self.log.info("聲紋登記完成（%d 段 %d 原型），鎖定生效",
                                      ENROLL_TARGET, len(prof))
                else:
                    self.log.info("聲紋登記中：%d/%d", len(self._collect),
                                  ENROLL_TARGET)
                if self.on_progress is not None:
                    try:
                        self.on_progress(len(self._collect) if not done
                                         else ENROLL_TARGET, ENROLL_TARGET,
                                         done)
                    except Exception:  # noqa: BLE001
                        pass
                # 登記料（包括湊滿嗰段）係owner本人嘅聲：一律放行唔 gate
                return True, -1.0
            if self._protos is None:
                return True, -1.0
            sims = self._protos @ emb            # (k,)
            i_near = int(np.argmax(sims))
            score = float(sims[i_near])          # 多原型：取最似嗰個
            is_long = n_samp >= int(MIN_DUR_S * SAMPLE_RATE)
            thr = THRESHOLD if is_long else SHORT_THR
            ok = score >= thr
            self.log.info("聲紋gate cos=%.2f thr=%.2f %s（%.2f秒段）",
                          score, thr, "過" if ok else "拒", n_samp / SAMPLE_RATE)
            if is_long and score >= THRESHOLD:
                # （用戶 12-08 15:2x『重建咗聲紋都認到其他人嘅聲』實錄）：
                # 舊設計连被拒段（cos>=ADAPT_FLOOR 0.26）都照 EMA 拉檔＝電視
                # 旁白被拒 3 次＝被吸 3 次＝cos 爬過 0.38 變合法洩入。而家淨係
                # 通過段先 drift（慢 EMA、只郁 nearest 原型）；被拒段留在檔外，
                # 8 個原型本身已覆蓋自己把聲嘅變化，唔需要「半信半疑自适应」。
                # 短段（<0.6s）emb 唔準＝連通過都唔 drift，防 dirty 更新。
                a = EMA_ALPHA
                upd = ((1 - a) * self._protos[i_near] + a * emb)
                self._protos[i_near] = (upd / max(float(np.linalg.norm(upd)),
                                                  1e-9)).astype(np.float32)
                self._passes += 1
                if self._passes % 20 == 0:
                    self.save()
            return ok, score
