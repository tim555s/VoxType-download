"""Session-wide safety net: 測試期間冒出嘅 WINWORD 一定清走（用戶要求：
每次測試完必須關閉佢開嘅程序）；用戶測試前已經開緊嘅唔會郁。"""
import subprocess

import pytest


def _pids_of(image: str) -> set:
    out = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
        capture_output=True, text=True).stdout
    pids = set()
    for ln in out.splitlines():
        p = ln.strip().split('","')
        if len(p) >= 2 and p[0].strip('"') == image:
            try:
                pids.add(int(p[1]))
            except ValueError:
                pass
    return pids


@pytest.fixture(scope="session", autouse=True)
def _no_zombie_word():
    before = _pids_of("WINWORD.EXE")
    yield
    for pid in _pids_of("WINWORD.EXE") - before:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                       capture_output=True)
