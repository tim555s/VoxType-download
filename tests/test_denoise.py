"""GTCRN 降噪（用戶 12-07：『降低噪音令聆聽更加準確』）。"""
import numpy as np

from pcinput.denoise import GTCRN_MODEL, SAMPLE_RATE, Denoiser


def test_denoise_passthrough_when_broken_or_short():
    d = Denoiser()
    d._broken = True
    x = np.ones(SAMPLE_RATE, dtype=np.float32)
    assert d.clean(x) is x                    # 標壊：原樣放行（唔會重試蝕時間）
    d2 = Denoiser()
    y = np.ones(100, dtype=np.float32)        # 太短段：唔過模型
    assert d2.clean(y) is y
    assert d2.clean(None) is None


def test_denoise_real_model_improves_real_speech():
    """真 GTCRN（535KB）＋真人口語 fixture（TTS 粵語句 16k mono）：
    加白噪（SNR≈-3dB）→ 降噪後 SNR 必須明显改善（實測 +12dB）、保長度。
    用合成 harmonic 做 case 唔得—GTCRN 會把「唔似人聲」嘅完美正弦當噪聲殺。"""
    import wave
    from pathlib import Path

    if not GTCRN_MODEL.exists():
        from pytest import skip
        skip("gtcrn_simple.onnx 唔喺度")
    fx = Path(__file__).parent / "fixtures" / "tts_zh.wav"
    if not fx.exists():
        from pytest import skip
        skip("tts_zh.wav fixture 唔喺度")
    with wave.open(str(fx)) as w:
        assert w.getframerate() == SAMPLE_RATE
        v = np.frombuffer(w.readframes(w.getnframes()),
                          dtype=np.int16).astype(np.float32) / 32768.0
    rng = np.random.default_rng(11)
    mix = np.clip(v + rng.normal(0, 0.15, v.size), -1, 1).astype(np.float32)

    def snr(a, ref):
        return 10 * np.log10(np.sum(ref ** 2) / max(np.sum((a - ref) ** 2), 1e-9))

    d = Denoiser()
    out = d.clean(mix)
    assert out.shape == mix.shape             # 幀延遲補尾 → 長度對齊
    assert d._broken is False                 # 真模型載入成功
    m = min(200, len(v) - 1000)               # 對齊起點微調（TTS 頭靜音）
    v0 = v[m:]
    assert snr(out[m:], v0) > snr(mix[m:], v0) + 3.0
    assert snr(out[m:], v0) > 0.0             # 起碼回到訊號主導
