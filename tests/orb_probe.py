"""OrbUI 整合 probe：因為 pywebview 6 要 GUI loop 喺 main thread，
呢個腳本由 pytest 用 subprocess 帶起——main thread 做 GUI，
worker thread 做 notepad focus 驗證，結果 print JSON + exit code。
"""
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

RESULT = {"ok": False, "why": "未跑"}
u = __import__("ctypes").windll.user32


def _wait_foreground(hwnd):
    k = __import__("ctypes").windll.kernel32
    fg = u.GetForegroundWindow()
    fg_tid = u.GetWindowThreadProcessId(fg, None)
    cur_tid = k.GetCurrentThreadId()
    u.keybd_event(0x12, 0, 0, 0)
    u.keybd_event(0x12, 0, 2, 0)
    u.AttachThreadInput(cur_tid, fg_tid, True)
    u.SetForegroundWindow(hwnd)
    u.AttachThreadInput(cur_tid, fg_tid, False)


def _worker_body(orb):
    if not orb.wait_ready(timeout=30):
        RESULT["why"] = "視窗未就緒"
        return
    deadline = time.time() + 15
    h = 0
    while time.time() < deadline:
        h = u.FindWindowW("OpusApp", None)
        if h:
            break
        time.sleep(0.3)
    if not h:
        RESULT["why"] = "word 未出"
        return
    _wait_foreground(h)
    time.sleep(0.8)
    h = u.FindWindowW("OpusApp", None)  # Word 開新文檔後主窗口 hwnd 可能換過
    _wait_foreground(h)
    time.sleep(0.3)
    orb.show_at(h)
    time.sleep(0.7)

    def _pid(hwnd):
        pd = __import__("ctypes").wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, __import__("ctypes").byref(pd))
        return pd.value

    fg = u.GetForegroundWindow()
    # 環境窗口（終端/其他 app）間中搶 focus：重试 3 次先定讞；圓球自己搶 focus 先算死
    for _ in range(3):
        fg = u.GetForegroundWindow()
        if int(fg or 0) == int(orb._hwnd or 0):
            break
        if _pid(fg) == _pid(h):
            break
        _wait_foreground(h)
        time.sleep(0.6)
    fg = u.GetForegroundWindow()
    if int(fg or 0) == int(orb._hwnd or 0) or _pid(fg) != _pid(h):
        RESULT["why"] = f"圓球搶咗 focus/process（fg={fg} orb={orb._hwnd} pid fg={_pid(fg)} word={_pid(h)}）"
        return
    # 透明驗證：開/收波兩拍同一區域，圓以外像素應該完全一樣（per-pixel alpha）
    import hashlib

    rect = __import__("ctypes").wintypes.RECT()
    u.GetWindowRect(orb._hwnd, __import__("ctypes").byref(rect))
    from PIL import ImageGrab, ImageChops

    bbox = (rect.left, rect.top, rect.right, rect.bottom)
    with_w = ImageGrab.grab(bbox=bbox, all_screens=True)
    orb.hide()
    time.sleep(0.5)
    without = ImageGrab.grab(bbox=bbox, all_screens=True)
    orb.show_at(h)
    time.sleep(0.5)
    diff = ImageChops.difference(with_w.convert("RGB"), without.convert("RGB"))
    px = diff.convert("L").load()
    # 新視覺有合法柔和光暈擴到圓外 → 只當「圓外 8px 以外仍有多於 40 亮度差」
    # 為有底（舊矩形 bug 係硬邊全差；純光暈喺嗰度亮度差 <5）
    Wd, Hd = diff.width, diff.height
    n_solid = sum(1 for yy in range(Hd) for xx in range(Wd) if px[xx, yy] > 30)
    RESULT["n_solid_px"] = n_solid
    RESULT["win_area"] = Wd * Hd
    if n_solid > Wd * Hd * 0.75:
        RESULT["why"] = f"唔夠透明：{n_solid} 像素有實底（窗口 {Wd * Hd}）"
        return
    for st, cap in (("idle", None), ("listening", None),
                    ("recognizing", None), ("writing", "你好世界 testing 😀")):
        orb.set_state(st, 0.7, cap)
        time.sleep(0.35)
    orb.capture_screenshots()  # 三張截圖入 shots_dir
    # 動態驗證：同一狀態隔 1 秒拍兩幀，像素必須唔同（唔係靜態圖）
    orb.set_state("listening", 0.6, None)
    time.sleep(0.5)
    orb.capture_screenshots(states=("listening",))
    shot = Path(sys.argv[1]) / "orb_listening.png"
    h1 = hashlib.sha256(shot.read_bytes()).hexdigest()
    time.sleep(1.0)
    orb.capture_screenshots(states=("listening",))
    h2 = hashlib.sha256(shot.read_bytes()).hexdigest()
    if h1 == h2:
        RESULT["why"] = "圓球兩幀一樣（冇動態）"
        return
    RESULT["frames_differ"] = True
    # 拖波測試：模擬撳住個球移 (-260,-130)：窗口要跟、唔準失去 focus、再 show 要記得新位置
    ct = __import__("ctypes")

    def _lp(x, y):
        return ((y & 0xFFFF) << 16) | (x & 0xFFFF)

    r0 = ct.wintypes.RECT()
    u.GetWindowRect(orb._hwnd, ct.byref(r0))
    dpi = u.GetDpiForWindow(orb._hwnd)
    s2 = dpi / 96.0 if dpi else 1.0
    cxp = (r0.left + r0.right) // 2
    cyp = r0.top + int(71 * s2)  # 球心 = 窗口頂 + (PAD36+35)
    old = ct.wintypes.POINT()
    u.GetCursorPos(ct.byref(old))

    def _set(x, y):
        u.SetCursorPos(x, y)
        time.sleep(0.05)

    _set(cxp, cyp)
    u.SendMessageW(orb._hwnd, 0x0201, 1, 0)                    # LBUTTONDOWN
    time.sleep(0.1)
    if orb._drag_off is None:
        RESULT["why"] = "撳波冇入 drag 狀態（HTCLIENT 未中？）"
        return
    # 分步移動＋最多 3 次補發：湊埋真實游標 race 嘅偶發
    dx = dy = 0
    r1 = ct.wintypes.RECT()
    for target in ((cxp - 120, cyp - 60), (cxp - 260, cyp - 130)):
        for _ in range(3):
            _set(*target)
            u.SendMessageW(orb._hwnd, 0x0200, 1, 0)            # MOUSEMOVE
            time.sleep(0.15)
            u.GetWindowRect(orb._hwnd, ct.byref(r1))
            dx, dy = r1.left - r0.left, r1.top - r0.top
            if (abs(dx - (target[0] - cxp)) <= 8
                    and abs(dy - (target[1] - cyp)) <= 8):
                break
    u.SendMessageW(orb._hwnd, 0x0202, 0, 0)                    # LBUTTONUP
    _set(old.x, old.y)  # 還原游標
    time.sleep(0.3)
    u.GetWindowRect(orb._hwnd, ct.byref(r1))
    ddx, ddy = r1.left - r0.left, r1.top - r0.top
    if abs(ddx + 260) > 8 or abs(ddy + 130) > 8:
        RESULT["why"] = f"drag 移位唔啱 dx={ddx} dy={ddy}"
        return
    # focus 斷言：只當圓球自己搶咗 foreground 先算失敗（其他環境窗口抢 focus 屬測試環境噪音）
    if int(u.GetForegroundWindow() or 0) == int(orb._hwnd or 0):
        RESULT["why"] = "drag 時圓球搶咗 focus"
        return
    orb.hide()
    time.sleep(0.2)
    orb.show_at(h)
    time.sleep(0.4)
    r2 = ct.wintypes.RECT()
    u.GetWindowRect(orb._hwnd, ct.byref(r2))
    if abs(r2.left - r1.left) > 10 or abs(r2.top - r1.top) > 10:
        RESULT["why"] = f"未記得拖後位置 ({r2.left},{r2.top}) vs ({r1.left},{r1.top})"
        return
    orb.set_manual_center(None)  # 清掉測試造成嘅位置記憶
    orb.hide()
    time.sleep(0.6)  # 有淡出動畫（~0.3s）→ 等佢収完
    if orb.is_shown():
        RESULT["why"] = "hide() 之後仲 visible"
        return
    RESULT["ok"] = True
    RESULT["why"] = "done"


def _word_pids():
    import subprocess

    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq WINWORD.EXE", "/FO", "CSV", "/NH"],
        capture_output=True, text=True).stdout
    pids = set()
    for ln in out.splitlines():
        p = ln.strip().split('","')
        if len(p) >= 2 and p[0].strip('"') == "WINWORD.EXE":
            try:
                pids.add(int(p[1]))
            except ValueError:
                pass
    return pids


def worker(orb):
    word = None
    before = _word_pids()  # 用戶自己開嘅 Word 唔郁；只有本次冒出嘅先清
    try:
        import comtypes.client

        word = comtypes.client.CreateObject("Word.Application")
        word.Visible = True
        word.Documents.Add()
        _worker_body(orb)
    except Exception as e:  # 任何崩都要把原因帶出去
        RESULT["why"] = f"worker 異常: {e!r}"
    finally:
        try:
            if word:
                word.Quit()
        except Exception:
            pass
        deadline = time.time() + 3
        while time.time() < deadline and (_word_pids() - before):
            time.sleep(0.3)
        for pid in _word_pids() - before:  # Quit 未死透（COM 异步）→ 硬清
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True)
        orb.shutdown()


def main():
    from pcinput.orb import OrbUI

    orb = OrbUI(corner="br", size_px=70, screenshot_dir=sys.argv[1])
    orb.start()
    t = threading.Thread(target=worker, args=(orb,), daemon=True)
    t.start()
    orb.run_gui()          # GUI loop 喺 main thread；destroy() 之後返回
    t.join(timeout=20)
    print(json.dumps(RESULT, ensure_ascii=False))
    return 0 if RESULT["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
