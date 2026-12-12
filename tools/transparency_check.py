"""透明診斷（唔用記事本）：用 Word 攞 focus → 圓球 show 喺角落 →
桌面截圖對比圓球角落像素：同桌面一樣 = 透明成功。
"""
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ctypes  # noqa: E402

u = ctypes.windll.user32
RESULT = {"ok": False, "why": ""}


def force_fg(hwnd):
    k = ctypes.windll.kernel32
    fg = u.GetForegroundWindow()
    fg_tid = u.GetWindowThreadProcessId(fg, None)
    u.keybd_event(0x12, 0, 0, 0)
    u.keybd_event(0x12, 0, 2, 0)
    u.AttachThreadInput(k.GetCurrentThreadId(), fg_tid, True)
    u.SetForegroundWindow(hwnd)
    u.AttachThreadInput(k.GetCurrentThreadId(), fg_tid, False)


def grab(bbox=None):
    from PIL import ImageGrab

    return ImageGrab.grab(bbox=bbox, all_screens=True)


def worker(orb):
    word = None
    try:
        if not orb.wait_ready(timeout=30):
            RESULT["why"] = "orb 未就緒"
            return
        import comtypes.client

        word = comtypes.client.CreateObject("Word.Application")
        word.Visible = True
        word.Documents.Add()
        h = 0
        end = time.time() + 12
        while time.time() < end:
            h = u.FindWindowW("OpusApp", None)
            if h:
                break
            time.sleep(0.3)
        if not h:
            RESULT["why"] = "Word 未出"
            return
        force_fg(h)
        time.sleep(1.5)
        orb.show_at(h)
        time.sleep(1.0)
        oh = orb._hwnd()
        if not oh:
            RESULT["why"] = "orb hwnd 攞唔到"
            return

        class RECT(ctypes.Structure):
            _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                        ("r", ctypes.c_long), ("b", ctypes.c_long)]

        rc = RECT()
        u.GetWindowRect(oh, ctypes.byref(rc))
        bbox = (rc.l, rc.t, rc.r, rc.b)
        orb.hide()
        time.sleep(0.5)
        base = grab(bbox)
        u.ShowWindow(oh, 8)  # SW_SHOWNA：唔搶 focus 再次顯示
        time.sleep(1.0)
        after = grab(bbox)
        # 角落對角落（圓球圓形以外嘅位）
        w = rc.r - rc.l
        hgt = rc.b - rc.t
        for (x, y) in ((3, 3), (w - 3, hgt - 3)):
            b = base.getpixel((x, y))
            a = after.getpixel((x, y))
            RESULT[f"corner_{x}_{y}"] = {"before": b, "after": a, "same": b == a}
        same = all(v["same"] for k, v in RESULT.items() if k.startswith("corner_"))
        RESULT["ok"] = same
        RESULT["why"] = "透明 ✓" if same else "仲係唔透明（角落變咗色）"
    except Exception as e:  # noqa: BLE001
        RESULT["why"] = f"異常 {e!r}"
    finally:
        try:
            if word:
                word.Quit()
        except Exception:
            pass
        orb.shutdown()


def main():
    from pcinput.orb import OrbUI

    orb = OrbUI(corner="br", size_px=70, screenshot_dir=None)
    orb.start()
    t = threading.Thread(target=worker, args=(orb,), daemon=True)
    t.start()
    orb.run_gui()
    t.join(timeout=30)
    import json

    print(json.dumps(RESULT, ensure_ascii=False))
    return 0 if RESULT["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
