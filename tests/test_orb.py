"""orb.py 測試：位置計算純函數＋WebView2 偵測＋真視窗唔搶 focus 整合。"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from pcinput.orb import place_rect


def test_place_rect_bottom_right_avoids_show_desktop_strip():
    work = (0, 0, 1920, 1040)  # 工作區（已扣 taskbar）
    x, y, w, h = place_rect(work, 280, "br")
    assert (w, h) == (280, 280)
    assert x + w <= 1920 - 48 + 1  # 右邊留咗 ≥48px（顯示桌面條）
    assert y + h == 1040 - 16      # 底邊 pad 16


def test_place_rect_bc_center():
    work = (0, 0, 1920, 1040)
    x, y, w, h = place_rect(work, 70, "bc")
    assert (w, h) == (70, 70)
    assert x == (1920 - 70) // 2   # 用戶裁決：屏幕底部中間
    assert y + h == 1040 - 16


def test_place_rect_all_corners_inside_work():
    work = (1920, 0, 1920, 1040)  # 第二螢幕
    for corner in ("tl", "tr", "bl", "br", "bc", "tc"):
        x, y, w, h = place_rect(work, 280, corner)
        assert work[0] <= x and x + w <= work[0] + work[2]
        assert work[1] <= y and y + h <= work[1] + work[3]


def test_compute_show_rect_manual_center_roundtrip():
    """用戶拖過 → 球心還原喺 DIP 記低嘅位置（scale 1.25）。"""
    from pcinput.orb import ORB_PAD_DIP, compute_show_rect

    px, py, pw, ph = compute_show_rect((0, 0, 3440, 1380), 70, "bc", 1.25, (900, 500))
    s = 1.25
    assert abs((px + pw // 2) / s - 900) <= 1.5
    assert abs((py + round((ORB_PAD_DIP + 35) * s)) / s - 500) <= 1.5


def test_compute_show_rect_manual_clamped_to_work():
    from pcinput.orb import compute_show_rect

    px, py, pw, ph = compute_show_rect((0, 0, 1920, 1040), 70, "bc", 1.0, (5, 5))
    assert px >= 0 and py >= 0
    assert px + pw <= 1920 and py + ph <= 1040


def test_compute_show_rect_default_corner_bc_centered():
    from pcinput.orb import ORB_PAD_DIP, compute_show_rect

    px, py, pw, ph = compute_show_rect((0, 0, 1920, 1040), 70, "bc", 1.0, None)
    off = ORB_PAD_DIP + 35
    assert abs((px + pw // 2) - 960) <= 1  # 屏幕水平中間
    assert py + off == 1040 - 16 - 70 + 35  # 球心垂直位置同 place_rect 一致





def test_orb_shows_without_stealing_focus(tmp_path):
    """pywebview 6 要 main thread → 用 subprocess probe 跑真視窗驗證。"""
    shots = tmp_path / "shots"
    res = {}
    for attempt in range(2):  # 真桌面環境偶發（用戶郁滑鼠/其他 app 搶 focus）→ 容許重跑一次
        r = subprocess.run(
            [sys.executable, str(Path(__file__).parent / "orb_probe.py"), str(shots)],
            capture_output=True, text=True, timeout=180,
        )
        try:
            res = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            res = {"why": f"無輸出 rc={r.returncode} stderr={r.stderr[-400:]}"}
        if res.get("ok"):
            break
        if attempt == 0:
            time.sleep(1.0)
    # 證據留低喺 docs/screenshots（验收用）
    docs_shots = Path(__file__).parent.parent / "docs" / "screenshots"
    docs_shots.mkdir(parents=True, exist_ok=True)
    for p in shots.glob("orb_*.png"):
        shutil.copy(p, docs_shots / p.name)
    assert res.get("ok"), res["why"]
    # （選單讓位測試已連機制一併撤走：波波永久企實用戶拖位）


def test_is_double_click_detector():
    """波波窗冇 CS_DBLCLKS—手動雙撳偵測（用戶 12-07 雙撳暫停功能嘅根）。"""
    from pcinput.orb import is_double_click
    # 400ms 內同位再撳 = 雙撳
    assert is_double_click((10.0, 500, 700), 10.35, 505, 695, 0.5) is True
    # 太慢 = 兩個單撳
    assert is_double_click((10.0, 500, 700), 10.80, 500, 700, 0.5) is False
    # 撳咗兩下但郁咗好遠（拖咗去新位）= 唔算雙撳
    assert is_double_click((10.0, 500, 700), 10.2, 900, 700, 0.5) is False
    # 冇上次 down
    assert is_double_click(None, 10.2, 500, 700, 0.5) is False
    # 負時間（時鐘怪）= 唔算
    assert is_double_click((10.0, 500, 700), 9.8, 500, 700, 0.5) is False


def test_caption_typewriter_semantics():
    """幻彩字幕打字機嘅 set_state 語義（用戶 12-07 17:3x）：
    None=唔碰（等淡散）；新文字=重新打字；同句=唔重打；""=即刻清。"""
    import threading
    from pcinput.orb import OrbUI
    o = object.__new__(OrbUI)
    o._lock = threading.Lock()
    o._cap_text = None
    o._cap_t = 0.0
    o._cap_age = 0.0
    o._state = ("idle", 0.0, None)
    o.set_state("writing", 1.0, "你好世界")
    assert o._state[2] == "你好世界" and o._cap_t == 0.0   # 由第 0 字打起
    o._cap_t = 2.0
    o.set_state("listening", 0.0)                          # None＝唔碰
    assert o._state[2] == "你好世界" and o._cap_t == 2.0
    o.set_state("listening", 0.0, "聲紋 3/8")              # 新句＝重新打字
    assert o._state[2] == "聲紋 3/8" and o._cap_t == 0.0
    o._cap_t = 5.0
    o.set_state("listening", 0.5, "聲紋 3/8")              # 同句唔重打
    assert o._cap_t == 5.0
    o.set_state("listening", 0.0, "")                      # 空串＝即刻清
    assert o._state[2] == ""
