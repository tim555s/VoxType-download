"""vad.py 測試：用真 silero model ＋ test_wavs 嘅聲造合成流，check 分段。"""
import numpy as np
import pytest

from pcinput.audio import open_wav
from pcinput.vad import SentenceSegmenter

Z = lambda s: np.zeros(int(s * 16000), dtype=np.float32)


def _load(name):
    src = open_wav(f"models/test_wavs/{name}.wav")
    parts = []
    while (c := src.read_chunk()) is not None:
        parts.append(c)
    return np.concatenate(parts)


@pytest.fixture(autouse=True)
def _need_models():
    import os
    if not os.path.exists("models/silero_vad.onnx"):
        pytest.skip("未落 silero model")


def _run(stream):
    seg = SentenceSegmenter(threshold=0.5, end_silence_s=0.6, min_len_s=0.35)
    out = []
    for i in range(0, len(stream), 512):
        seg.feed(stream[i: i + 512])
        while (s := seg.pop_segment()) is not None:
            out.append(s)
    return out


def _speech_span(x):
    """用 RMS 包絡搵一段音頻入面「有聲」嘅起迄秒數（俵斷言做基準）。"""
    hop = 160
    x = x[: len(x) // hop * hop]
    rms = np.sqrt((x.reshape(-1, hop) ** 2).mean(axis=1))
    idx = np.where(rms > 0.01)[0]
    assert len(idx) > 0
    return idx[0] * hop / 16000, (idx[-1] + 1) * hop / 16000


def test_one_utterance_one_segment():
    zh = _load("zh")
    fs, ls = _speech_span(zh)
    stream = np.concatenate([Z(0.5), zh, Z(1.0)])
    segs = _run(stream)
    assert len(segs) == 1, f"應該 1 段，實際 {len(segs)}"
    s = segs[0]
    assert abs(s.start_s - (0.5 + fs)) < 0.4, (s.start_s, fs)
    assert abs(s.end_s - (0.5 + ls)) < 0.4, (s.end_s, ls)
    assert len(s.samples) >= int(0.35 * 16000)


def test_two_utterances_two_segments():
    zh, yue = _load("zh"), _load("yue")
    stream = np.concatenate([Z(0.3), zh, Z(1.2), yue, Z(0.8)])
    segs = _run(stream)
    assert len(segs) == 2, f"應該 2 段，實際 {len(segs)}"
    assert segs[1].start_s > segs[0].end_s


def test_noise_only_no_segment():
    rng = np.random.default_rng(7)
    noise = rng.normal(0, 0.02, int(3 * 16000)).astype(np.float32)
    assert len(_run(noise)) == 0


def test_speech_active_flag():
    zh = _load("zh")
    seg = SentenceSegmenter()
    seg.feed(Z(0.3))
    assert seg.speech_active() is False
    half = zh[: len(zh) // 2]
    for i in range(0, len(half), 512):
        seg.feed(half[i: i + 512])
    assert seg.speech_active() is True
