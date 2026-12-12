"""語料録製：SAPI Tracy（zh-HK）TTS 渲染 → 22.05k resample 去 16k → data/corpus/*.wav。

（開發機咪高峰被硬件靜音，改渲染路線；真實人聲／咪高峰路徑留返目標機验收。）
reference.tsv：tab 分隔 <檔案>\t<參考字句>（繁體、數字寫阿拉伯）。
"""
from __future__ import annotations

import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

SR = 16000
SR_TTS = 22050
CORPUS = Path(__file__).resolve().parent.parent / "data" / "corpus"

SENTENCES = [
    "唔該幫我開咗呢個檔案先",
    "今日嘅會議改咗去下晝3點",
    "你得唔得閒幫我睇下呢封email",
    "個報價下晝之前要send俾客",
    "我想約張三傾嗰個project",
    "部電腦好慢可能要重啟一次",
    "請將呢段文字轉做書面語",
    "聽日朝早9點喺公司見",
    "份報告加埋圖同表格",
    "唔該複製呢個檔案去U盤",
    "個客話價太貴想打折",
    "我哋要喺星期五之前完成",
    "我幫你落咗個訂單請確認",
    "用WiFi連印表機得唔得",
    "個軟件更新咗要重新啟動",
]


def _render_tts(text: str) -> np.ndarray:
    """一句 TTS → float32 @22.05k mono（前後各加 1 秒靜音俾 VAD 落筆）。"""
    import comtypes.client

    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "t.wav"
        fm = comtypes.client.CreateObject("SAPI.SpAudioFormat")
        fm.Type = 7  # 22kHz 16bit mono
        st = comtypes.client.CreateObject("SAPI.SpFileStream")
        st.Open(str(wav), 3, fm)  # SSFMCreateForWrite
        voice = comtypes.client.CreateObject("SAPI.SpVoice")
        voices = voice.GetVoices()
        for i in range(voices.Count):
            v = voices.Item(i)
            if "ZH-HK" in v.Id.upper() or "HongKong" in v.GetDescription():
                voice.Voice = v
                break
        voice.Rate = -2
        voice.AudioOutputStream = st
        voice.Speak(text)
        st.Close()
        with wave.open(str(wav)) as w:
            raw = w.readframes(w.getnframes())
            x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    from pcinput.audio import _resample_fft

    x = _resample_fft(x, SR_TTS, SR)
    pad = np.zeros(SR, dtype=np.float32)
    return np.concatenate([pad, x, pad])


def _write_wav(path: Path, x: np.ndarray) -> None:
    pcm = (np.clip(x, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main() -> int:
    CORPUS.mkdir(parents=True, exist_ok=True)
    rows = []
    for i, text in enumerate(SENTENCES, 1):
        audio = _render_tts(text)
        rms = float(np.sqrt(np.mean(audio * audio)))
        print(f"[{i:02d}/15] {text}  rms={rms:.4f} dur={len(audio)/SR:.2f}s")
        name = f"c{i:02d}.wav"
        _write_wav(CORPUS / name, audio)
        rows.append(f"{name}\t{text}")
    (CORPUS / "reference.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    print("語料完成 →", CORPUS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
