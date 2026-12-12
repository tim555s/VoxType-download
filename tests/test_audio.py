"""audio.py 測試：WAV 檔案源（重採樣去 16k/512 樣本 chunk）＋無 mic 錯誤。"""
import wave

import numpy as np
import pytest

from pcinput.audio import ChunkSource, NoMicError, open_mic, open_wav


def _make_wav(tmp_path, sr, nframes, channels=1):
    p = tmp_path / f"t_{sr}_{channels}.wav"
    t = np.arange(nframes) / sr
    sig = (np.sin(2 * np.pi * 440 * t) * 12000).astype(np.int16)
    with wave.open(str(p), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sr)
        frames = np.column_stack([sig] * channels).ravel() if channels > 1 else sig
        w.writeframes(frames.tobytes())
    return p


@pytest.mark.parametrize("sr", [16000, 48000, 44100])
def test_open_wav_chunks_are_512_at_16k(tmp_path, sr):
    src = open_wav(_make_wav(tmp_path, sr, int(sr * 1.0)))
    assert isinstance(src, ChunkSource)
    total = 0
    while (chunk := src.read_chunk()) is not None:
        assert chunk.dtype == np.float32
        assert len(chunk) <= 512
        total += len(chunk)
    # 1 秒音頻應該約 16000 個樣本（重採樣端點 ±1%）
    assert abs(total - 16000) <= 160, f"{sr}->16k 得 {total}"
    assert src.read_chunk() is None  # EOF 穩定返 None


def test_open_wav_stereo_to_mono(tmp_path):
    src = open_wav(_make_wav(tmp_path, 48000, 48000, channels=2))
    total = 0
    while (chunk := src.read_chunk()) is not None:
        assert chunk.ndim == 1
        total += len(chunk)
    assert abs(total - 16000) <= 160


def test_open_mic_invalid_device_raises_nomicker():
    with pytest.raises(NoMicError):
        open_mic(device=999)


def test_mic_watchdog_reopens_on_silent_death(monkeypatch):
    """用戶 12-08 14:0x 實錄：PortAudio stream 靜悄悄 abort＝VAD 死等 q.get()
    ＝波波識郁但零段、寫唔出嘢。watchdog：5 秒冇 chunk 即重開 stream 復活。"""
    import numpy as np
    import pcinput.audio as aud

    opens = {"n": 0}

    class FakeStream:
        def __init__(self, **kw):
            opens["n"] += 1
            # 第二次先至有真 data（第一次＝假死模拟：callback 永遠唔吐）
            if opens["n"] >= 2:
                kw["callback"](np.zeros((512, 1), dtype="float32"))

        def start(self):
            pass

        def stop(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(aud.sd, "InputStream", FakeStream)
    monkeypatch.setattr(aud, "_STALL_S", 0.05)
    src = aud.open_mic()
    chunk = src.read_chunk()          # 假死 → watchdog 重開 → 攞到 chunk
    assert chunk is not None and len(chunk) == 512
    assert opens["n"] >= 2            # 確實重開過
    src.close()                       # close 吞錯、唔爆


def test_mic_close_wakes_reader_promptly(monkeypatch):
    """stop race fix（py-spy 實錄 Thread-4 殭屍咪線程）：close() 之後
    read_chunk 要即刻返 None—唔可以再俾假死循環 trap 住（舊版 trap 5 秒
    ＝MicWorker.join(2s) 追唔切＝焦點进出一次留低一條未死咪線程）。"""
    import time
    import pcinput.audio as aud

    class FakeStream:
        def __init__(self, **kw):
            pass

        def start(self):
            pass

        def stop(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(aud.sd, "InputStream", FakeStream)
    src = aud.open_mic()
    src.close()
    t0 = time.monotonic()
    assert src.read_chunk() is None
    assert time.monotonic() - t0 < 0.3    # 即刻醒，冇入假死循環
