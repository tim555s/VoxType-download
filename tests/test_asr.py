"""asr.py 測試：SenseVoice int8 載入＋廣東話 sample 辨識（需 models/）。"""
import re
import time
import wave

import numpy as np
import pytest

from pcinput.asr import SENSEVOICE_DIR, Transcription, load_sensevoice

pytestmark = pytest.mark.skipif(
    not (SENSEVOICE_DIR / "model.int8.onnx").exists(), reason="未落模型"
)


def _read_wav_f32(path):
    """讀 16kHz mono PCM16 wav -> float32。"""
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return data.astype(np.float32) / 32768.0


def test_load_and_transcribe_yue_sample():
    t0 = time.perf_counter()
    tr = load_sensevoice()
    load_s = time.perf_counter() - t0
    print(f"\n[ACCEPTANCE] SenseVoice int8 模型載入 = {load_s:.2f}s")
    assert load_s < 10.0  # 验收目標 ≤3s；呢度淨係防極端異常

    samples = _read_wav_f32("models/test_wavs/yue.wav")
    t1 = time.perf_counter()
    result = tr.transcribe(samples)
    dur_s = time.perf_counter() - t1
    print(f"[ACCEPTANCE] {len(samples)/16000:.1f}s 廣東話音頻辨識 = {dur_s:.3f}s")

    assert isinstance(result, Transcription)
    text = result.text
    assert text, "辨識輸出空"
    assert "<|" not in text, f"輸出仲有 tag：{text}"
    assert re.search(r"[\u4e00-\u9fff]", text), f"輸出冇中文字：{text}"
    print(f"[ACCEPTANCE] yue.wav -> {text}")
