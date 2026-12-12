"""模型檔案落機 gate test：檔要喺度、大細啱、sha256 吻合。"""
import hashlib

import pytest

from tools.fetch_models import FILES, TEST_WAVS_DIR


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


@pytest.mark.parametrize(
    "url,rel,sha,min_bytes",
    [(u, rel, sha, mb) for u, (rel, sha, mb) in FILES.items()],
)
def test_model_file_present_and_verified(url, rel, sha, min_bytes):
    from tools.fetch_models import MODELS_ROOT

    p = MODELS_ROOT / rel
    assert p.exists(), f"缺模型檔：{p}（跑 tools/fetch_models.py）"
    size = p.stat().st_size
    assert size >= min_bytes, f"{rel} 大細唔啱：{size} < {min_bytes}"
    assert sha, f"{rel} 未 pin sha256"
    assert _sha256(p) == sha, f"{rel} sha256 唔吻合（可能落機跌數）"


def test_test_wavs_present():
    wavs = list(TEST_WAVS_DIR.glob("*.wav"))
    assert len(wavs) >= 3, f"test_wavs 太少：{len(wavs)}"
