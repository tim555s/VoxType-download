"""tools/cer.py 嘅純函數測試。"""
from tools.cer import cer, normalize


def test_normalize_ignores_punct_and_unifies_digits():
    assert normalize("你好，世界！") == "你好世界"
    assert normalize("3點") == normalize("三點")
    assert normalize("Email") == "email"


def test_cer_zero_when_only_punct_diff():
    assert cer("唔該開檔。", "唔該，開檔") == 0.0


def test_cer_digits_itn_not_error():
    assert cer("下晝3點開會", "下晝三點開會") == 0.0


def test_cer_counts_substitution():
    # 長度 4，改 1 字 → 0.25
    assert abs(cer("你好世界", "你好地界") - 0.25) < 1e-9


def test_cer_insertion_deletion():
    assert abs(cer("你好世界", "你好") - 0.5) < 1e-9
