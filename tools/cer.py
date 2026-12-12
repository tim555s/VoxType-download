"""CER 計算法（交付守門）：字級 edit distance。

規則（design §5）：標點／空白唔計错误；數字 ITN 當等價（兩邊統一轉中文數字）；
英文保留（細階唔計大細企）；粵語正字計啱。
"""
from __future__ import annotations

_DIGITS = {
    "0": "零", "1": "一", "2": "二", "3": "三", "4": "四",
    "5": "五", "6": "六", "7": "七", "8": "八", "9": "九",
}
_DROP = set("，。、！？；：\u3000 ,.!?;:「」『』（）()《》【】[]<>-—_~`\"'‘’“”\n\t\r")


def normalize(s: str) -> str:
    out = []
    for ch in s:
        if ch in _DROP:
            continue
        if ch in _DIGITS:
            out.append(_DIGITS[ch])
            continue
        if ch == ".":
            continue
        out.append(ch.lower())
    return "".join(out)


def edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(ref: str, hyp: str) -> float:
    r, h = normalize(ref), normalize(hyp)
    if not r:
        return 0.0 if not h else 1.0
    return edit_distance(r, h) / len(r)


if __name__ == "__main__":
    import sys

    print(f"{cer(sys.argv[1], sys.argv[2]):.4f}")
