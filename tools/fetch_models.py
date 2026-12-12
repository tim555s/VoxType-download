"""開發機專用：落模型（ sherpa-onnx asr-models release）。

重跑得冧檔（sha 吻合就跳過）。目標機唔使跑呢個——模型跟 package 行。
"""
from __future__ import annotations

import hashlib
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS_ROOT = ROOT / "models"
CACHE = ROOT / ".cache"

SENSEVOICE_DIR = MODELS_ROOT / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
TEST_WAVS_DIR = MODELS_ROOT / "test_wavs"

# 直接落嘅檔：url -> (models 下嘅相對路徑, sha256（空=未 pin）, 最少 bytes)
FILES = {
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx": (
        "silero_vad.onnx",
        "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6",
        600_000,
    ),
    "TARBALL/model.int8.onnx": (
        "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/model.int8.onnx",
        "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51",
        200_000_000,
    ),
    "TARBALL/tokens.txt": (
        "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/tokens.txt",
        "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc",
        10_000,
    ),
    # 聲紋鎖定（商用）：3dspeaker campplus 中英訓練 embedding 模型
    "https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/main/"
    "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx": (
        "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
        "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b",
        28_000_000,
    ),
}

# sensevoice int8 tarball（內含 model.int8.onnx、tokens.txt、test_wavs/）
TARBALL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2"
)
TARBALL_SHA = "7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e"
TARBALL_MIN = 150_000_000


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"落 {url}\n  -> {dest}")
    with urllib.request.urlopen(url) as r:
        clen = int(r.headers.get("Content-Length", "0"))
        tmp = dest.with_suffix(dest.suffix + ".part")
        got = 0
        with open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
                got += len(chunk)
        if clen and got != clen:
            raise SystemExit(f"跌數：Content-Length {clen} 但得 {got} bytes")
        tmp.replace(dest)


def ensure_direct(url: str, rel: str, sha: str, min_bytes: int) -> None:
    dest = MODELS_ROOT / rel
    if dest.exists() and sha and sha256_file(dest) == sha:
        print(f"跳過（sha 吻合）：{rel}")
        return
    download(url, dest)
    size = dest.stat().st_size
    if size < min_bytes:
        raise SystemExit(f"{rel} 大細唔啱：{size} < {min_bytes}")
    new = sha256_file(dest)
    print(f"  sha256({rel}) = {new}")
    if not sha:
        print("  （sha 未 pin，寫返入 FILES）")


def ensure_tarball() -> None:
    tar = CACHE / "sensevoice-int8-2024-07-17.tar.bz2"
    if not (tar.exists() and TARBALL_SHA and sha256_file(tar) == TARBALL_SHA):
        download(TARBALL_URL, tar)
        if tar.stat().st_size < TARBALL_MIN:
            raise SystemExit(f"tarball 大細唔啱：{tar.stat().st_size}")
        print(f"  sha256(tarball) = {sha256_file(tar)}")
    # 解需要的成員（唔解成個 tar 慳時間/空間）
    wanted_prefix = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/"
    with tarfile.open(tar, "r:bz2") as tf:
        for m in tf.getmembers():
            if not m.isfile() or not m.name.startswith(wanted_prefix):
                continue
            tail = m.name[len(wanted_prefix):]
            if tail.startswith("test_wavs/"):
                out = TEST_WAVS_DIR / tail[len("test_wavs/"):]
            elif tail in ("model.int8.onnx", "tokens.txt"):
                out = SENSEVOICE_DIR / tail
            else:
                continue
            if out.exists():
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(m)
            with open(out, "wb") as f:
                while chunk := src.read(1 << 20):
                    f.write(chunk)
            print(f"  解出 {out.relative_to(ROOT)}（{out.stat().st_size} bytes）")


def main() -> None:
    ensure_tarball()
    for url, (rel, sha, mb) in FILES.items():
        if url.startswith("TARBALL/"):
            continue  # tarball 已解出
        ensure_direct(url, rel, sha, mb)
    print("全部模型就緒。")


if __name__ == "__main__":
    sys.exit(main())
