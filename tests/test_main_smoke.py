"""main.py 真 smoke：起實底全流程 6 秒再自動收工，檢查 exit 0 ＋日誌有始有終。"""
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
LOG = Path(os.environ.get("APPDATA", ".")) / "VoxType" / "VoxType.log"


def test_cleanup_junk_caps_faulthandler_and_shots(tmp_path, monkeypatch):
    """用戶 12-08 14:4x：runtime 緩存唔可以越堆越大。_cleanup_junk：
    faulthandler.log 過 2MB 即截；shots 入面 7 日舊截圖即刪（新嘅保留）。"""
    import pcinput.main as m

    (tmp_path / "faulthandler.log").write_bytes(b"x" * 3_000_000)
    shots = tmp_path / "shots"
    shots.mkdir()
    old = shots / "old.png"
    old.write_bytes(b"old")
    ancient = time.time() - 8 * 86400
    os.utime(old, (ancient, ancient))
    fresh = shots / "fresh.png"
    fresh.write_bytes(b"fresh")

    monkeypatch.setattr(m, "APPDATA", tmp_path)
    m._cleanup_junk()

    assert (tmp_path / "faulthandler.log").stat().st_size < 1_000
    assert not old.exists() and fresh.exists()
    # 冇 shots 目錄／細 faulthandler 都唔好爆炸
    (tmp_path / "faulthandler.log").write_text("small")
    fresh.unlink()
    shots.rmdir()
    m._cleanup_junk()


def test_main_smoke_start_and_quit():
    before = LOG.stat().st_size if LOG.exists() else 0
    t0 = time.time()
    r = subprocess.run(
        [sys.executable, "-m", "pcinput.main"],
        cwd=str(ROOT),
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "PCINPUT_SMOKE_SECONDS": "6"},
    )
    assert r.returncode == 0, f"exit {r.returncode}\nSTDOUT: {r.stdout[-800:]}\nSTDERR: {r.stderr[-1500:]}"
    dur = time.time() - t0
    assert 5.5 <= dur < 40, f"smoke 運行時間異常: {dur:.1f}s"
    with LOG.open("r", encoding="utf-8") as f:
        f.seek(before)
        tail = f.read()
    assert "app 啟動" in tail, tail[-800:]
    assert "VoxType 收工" in tail, tail[-800:]
    # 防回归：FocusSentinel 必須真的啟動（以前漏 sentinel.start()，圓球永遠唔出）
    assert "焦點 hook 註冊：True" in tail, tail[-800:]
    assert "UIA 查詢線程就緒" in tail, tail[-800:]
