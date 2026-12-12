"""後處理：tag 清理 → （可選）粵普規則 → 簡→港式繁體（OpenCC s2hk）。"""
from __future__ import annotations

import functools
import json
import re
import unicodedata
from pathlib import Path

from opencc import OpenCC

_TAG_RE = re.compile(r"<\|[^|>]*\|>")
_HAS_WORD_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")


@functools.lru_cache(maxsize=1)
def _cc() -> OpenCC:
    return OpenCC("s2hk")


@functools.lru_cache(maxsize=1)
def _rules() -> list[tuple[str, str]]:
    data = json.loads(
        (Path(__file__).parent / "yue2sch_dict.json").read_text(encoding="utf-8")
    )
    return sorted(data.items(), key=lambda kv: -len(kv[0]))


def clean_zh(s: str) -> str:
    """去掉 SenseVoice 嘅 language/tag token，並執埋多餘空白。"""
    s = _TAG_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def to_hant(s: str) -> str:
    """簡體→港式繁體（s2hk，唔係 s2t：裏/裡 呢類要港式字形）。"""
    return _cc().convert(s)


def yue2sch(s: str) -> str:
    """廣東話書面語→基本標準書面語：規則辭典、最長匹配優先。best-effort。"""
    rules = _rules()
    out: list[str] = []
    i = 0
    while i < len(s):
        for src, dst in rules:
            if s.startswith(src, i):
                out.append(dst)
                i += len(src)
                break
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def is_junk(s: str) -> bool:
    """空/單字/同一字重複/淨標點 → 垃圾段，唔好寫入。"""
    s = s.strip()
    if not s or len(s) == 1:
        return True
    if len(set(s)) == 1:
        return True
    return not _HAS_WORD_RE.search(s)


def strip_punctuation(t: str) -> str:
    """去標點：刪掉所有 Unicode P 類字符（，。！？、；：「」（）,.!?…），保留文字/數字/emoji；
    連串空白壓成一個。用戶要求「去除標點符號」開關。"""
    out = [ch for ch in t if not unicodedata.category(ch).startswith("P")]
    return re.sub(r"[ \t]{2,}", " ", "".join(out)).strip()


def finalize(raw: str, written_mode: bool, strip_punct: bool = False,
             script: str = "hant") -> str:
    """辨識原始輸出 → 客戶最終文字。written_mode=True 先過粵普規則層。
    script="hant" 轉港式繁體（s2hk）；"hans" 唔轉（SenseVoice 原生已係簡體）。"""
    t = clean_zh(raw)
    if written_mode:
        t = yue2sch(t)
    if script != "hans":
        t = to_hant(t)
    if strip_punct:
        t = strip_punctuation(t)
    return t
