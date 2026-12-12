"""音源：統一做 16kHz mono float32、每次 512 樣本嘅 ChunkSource。

WAV 檔案源用嚟做測試同檔案注入验收；mic 源用 sounddevice（PortAudio 內置喺 wheel）。
"""
from __future__ import annotations

import logging
import queue
import time
import wave
from pathlib import Path
from typing import Optional, Protocol, runtime_checkable

import numpy as np
import sounddevice as sd

TARGET_SR = 16000
DEFAULT_BLOCK = 512  # silero VAD 16k 要求 window = 512
_STALL_S = 5.0     # 咪高峰假死判定期（watchdog）
_POLL_S = 0.5      # q.get 短 polling：close() 後 ≤0.5 秒內醒返（stop race fix）


class NoMicError(RuntimeError):
    """冇可用收音裝置（或 device id 冇效）。"""


@runtime_checkable
class ChunkSource(Protocol):
    def read_chunk(self) -> Optional[np.ndarray]: ...


def _resample_fft(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    """FFT 頻域重採樣（speech 用途够；唔使 scipy，audioop 又 deprecated）。"""
    n_in = len(x)
    n_out = int(round(n_in * sr_out / sr_in))
    X = np.fft.rfft(x)
    idx = np.round(np.arange(n_out // 2 + 1) * (sr_out / n_out) / sr_in * n_in).astype(int)
    X_new = np.zeros(len(idx), dtype=complex)
    valid = idx < len(X)
    X_new[valid] = X[idx[valid]]
    return np.fft.irfft(X_new, n=n_out)


class _WavSource:
    """讀 PCM16 wav -> 重採樣 16k mono -> 逐 512 樣本送出；EOF 返 None。"""

    def __init__(self, path, blocksize: int = DEFAULT_BLOCK):
        with wave.open(str(path), "rb") as w:
            sr = w.getframerate()
            ch = w.getnchannels()
            if w.getsampwidth() != 2:
                raise ValueError(f"淨支援 PCM16 wav：{path}")
            raw = w.readframes(w.getnframes())
        data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if ch == 2:
            data = data.reshape(-1, 2).mean(axis=1)
        elif ch > 2:
            data = data.reshape(-1, ch).mean(axis=1)
        if sr != TARGET_SR:
            data = _resample_fft(data, sr, TARGET_SR).astype(np.float32)
        self._data = data
        self._pos = 0
        self._block = blocksize

    def read_chunk(self) -> Optional[np.ndarray]:
        if self._pos >= len(self._data):
            return None
        chunk = self._data[self._pos: self._pos + self._block]
        self._pos += len(chunk)
        return chunk


def open_wav(path, blocksize: int = DEFAULT_BLOCK) -> ChunkSource:
    return _WavSource(Path(path), blocksize)


class _MicSource:
    """sounddevice 輸入回調入佇列；read_chunk 阻塞等下一 chunk。

    自癒 watchdog（用戶 12-08 14:0x『關聲紋就 lag、波波唔識寫』實錄）：
    PortAudio stream 會因音頻引擎切換／裝置被搶佔／WASAPI 格式變更而
    靜悄悄 abort—callback 停吐、佇列變空，VAD 線程喺 q.get() 死等到天長
    地久＝成條咪線零段＝波波識郁但永远寫唔出嘢。而家：5 秒冇 chunk 即判
    假死，stop/close 後重開 InputStream（重開失敗 3 秒再試），自動復活。
    """

    def __init__(self, device: Optional[int], blocksize: int):
        self._dev = device
        self._bs = blocksize
        self._q: queue.Queue[np.ndarray] = queue.Queue()
        self._stream: Optional[sd.InputStream] = None
        self._closed = False
        try:
            self._open()
        except (OSError, ValueError, RuntimeError, sd.PortAudioError) as e:
            raise NoMicError(f"開唔到收音裝置（device={device}）：{e}") from e

    def _open(self) -> None:
        self._stream = sd.InputStream(
            samplerate=TARGET_SR,
            channels=1,
            dtype="float32",
            blocksize=self._bs,
            device=self._dev,
            callback=self._cb,
        )
        self._stream.start()

    def _cb(self, indata, *_) -> None:
        # 永遠 put 去 while 迴圈讀緊嘅 self._q（重開後換新佇列都照中）
        self._q.put(indata[:, 0].copy())

    def read_chunk(self) -> Optional[np.ndarray]:
        # 短 polling（0.5s）+ 累積假死計時：close() 之後 ≤0.5 秒內醒返返
        # None（VAD 線程即刻完）。旧版 q.get() 長鎖 5 秒先醒＝stop 嘅
        # join(2s) 永遠追唔切＝焦點进出一次留低一條殭屍咪線程（py-spy
        # 實錄 Thread-4 未死＋Thread-473＝滚到 473 條線程，ORT 擠出
        # deadlock＝『成日聽唔到』嘅根源）
        stalled = 0.0
        while not self._closed:
            try:
                return self._q.get(timeout=_POLL_S)
            except queue.Empty:
                stalled += _POLL_S
                if stalled >= _STALL_S:
                    self._reopen()
                    stalled = 0.0
        return None

    def _reopen(self) -> None:
        log = logging.getLogger("pcinput")
        log.warning("咪高峰 %d 秒冇資料（音頻引擎切換／裝置被搶佔）—自動重開",
                    int(_STALL_S))
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:  # noqa: BLE001：stream 已死，任何 stop/close 錯都吞
            pass
        self._q = queue.Queue()
        while not self._closed:
            try:
                self._open()
                log.info("咪高峰已重開，繼續收音")
                return
            except Exception as e:  # noqa: BLE001：裝置未返＝等陣再試
                log.warning("咪高峰重開失敗：%s（3 秒後再試）", e)
                time.sleep(3.0)

    def close(self) -> None:
        self._closed = True  # 先封 read_chunk，先可以準時收工
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:  # noqa: BLE001
            pass


def open_mic(device: Optional[int] = None, blocksize: int = DEFAULT_BLOCK) -> ChunkSource:
    return _MicSource(device, blocksize)
