"""四件套寫入验收（spec §8.7）：Word／瀏覽器 textarea／Notepad 真注入＋UIA 讀回。
WeChat 未喺開發機安裝 → 標明目標機用戶側補測。
輸出每行：app｜結果｜讀回文字。全部串行。
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ctypes  # noqa: E402

u = ctypes.windll.user32
TOKEN = "pcinput验收測試abc123"


def force_foreground(hwnd: int) -> None:
    k = ctypes.windll.kernel32
    fg = u.GetForegroundWindow()
    fg_tid = u.GetWindowThreadProcessId(fg, None)
    u.keybd_event(0x12, 0, 0, 0)
    u.keybd_event(0x12, 0, 2, 0)
    u.AttachThreadInput(k.GetCurrentThreadId(), fg_tid, True)
    u.SetForegroundWindow(hwnd)
    u.AttachThreadInput(k.GetCurrentThreadId(), fg_tid, False)


def wait_window(cls: str, timeout: float = 15) -> int:
    end = time.time() + timeout
    while time.time() < end:
        h = u.FindWindowW(cls, None)
        if h:
            return h
        time.sleep(0.3)
    return 0


def focused_edit_info():
    from pcinput.inject import focused_edit_info as fei

    return fei()


def readback_any() -> str:
    import uiautomation as auto

    ctl = auto.GetFocusedControl()
    if ctl is None:
        return ""
    for getter in (
        lambda: ctl.GetTextPattern().DocumentRange.GetText(-1),
        lambda: ctl.GetValuePattern().Value,
        lambda: ctl.GetLegacyIAccessiblePattern().Value,
    ):
        try:
            v = getter()
            if v is not None:
                return v
        except Exception:
            continue
    return ""


def run_case(name: str, setup) -> bool:
    from pcinput.inject import InjectResult, make_injector

    injector = make_injector()
    proc = None
    try:
        proc = setup()
        info = focused_edit_info()
        if info is None:
            print(f"{name}｜FAIL｜焦點唔係編輯元素")
            return False
        res = injector.inject_text(TOKEN, info)
        if res != InjectResult.OK:
            print(f"{name}｜FAIL｜inject={res}")
            return False
        deadline = time.time() + 3
        got = ""
        while time.time() < deadline:
            got = readback_any()
            if TOKEN in got:
                break
            time.sleep(0.2)
        ok = TOKEN in got
        print(f"{name}｜{'PASS' if ok else 'FAIL'}｜讀回={got[:60]!r}")
        return ok
    finally:
        try:
            if proc is not None and getattr(proc, "kill", None):
                proc.kill()
        except Exception:
            pass


def setup_notepad():
    import subprocess as sp

    p = sp.Popen(["notepad.exe"])
    h = wait_window("Notepad")
    force_foreground(h)
    time.sleep(0.8)
    return p


def wait_window_title(title: str, timeout: float = 15) -> int:
    import ctypes

    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    found = []

    def cb(hwnd, _):
        buf = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, buf, 256)
        if buf.value == title:
            found.append(hwnd)
            return False
        return True

    end = time.time() + timeout
    while time.time() < end:
        found.clear()
        u.EnumWindows(EnumWindowsProc(cb), 0)
        if found:
            return found[0]
        time.sleep(0.3)
    return 0


def setup_edge():
    import shutil

    html = ROOT / ".cache" / "accept_textarea.html"
    html.parent.mkdir(exist_ok=True)
    html.write_text(
        "<html><head><title>PCINPUT_ACCEPT_TA</title></head><body style='margin:0'>"
        "<textarea id=t autofocus style='width:100vw;height:100vh;font-size:20px'></textarea>"
        "<script>document.getElementById('t').focus();</script></body></html>",
        encoding="utf-8",
    )
    edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    udir = str(ROOT / ".cache" / "edge-accept")
    shutil.rmtree(udir, ignore_errors=True)  # 乾淨 profile：冇崩潰氣球／還原提示
    p = subprocess.Popen([edge, "--app", f"file:///{html.as_posix()}",
                  f"--user-data-dir={udir}", "--no-first-run",
                  "--disable-session-crashed-bubble", "--hide-crash-restore-bubble"])
    h = wait_window_title("PCINPUT_ACCEPT_TA")
    pid = ctypes.c_ulong()
    u.GetWindowThreadProcessId(h, ctypes.byref(pid))
    p.kill = lambda pid=pid.value: subprocess.run(
        ["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
    force_foreground(h)
    time.sleep(1.2)
    # textarea autofocus 一般已經喺度；再 click 窗中心（textarea 鋪滿）保底
    _click_center(h)
    time.sleep(0.5)
    return p


def _click_center(hwnd: int) -> None:
    import ctypes

    class RECT2(ctypes.Structure):
        _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                    ("r", ctypes.c_long), ("b", ctypes.c_long)]

    class MI(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long),
                    ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_ulonglong)]

    class IN(ctypes.Structure):
        class U(ctypes.Union):
            _fields_ = [("mi", MI)]

        _anonymous_ = ("u",)
        _fields_ = [("type", ctypes.c_ulong), ("u", U)]

    rc = RECT2()
    u.GetWindowRect(hwnd, ctypes.byref(rc))
    cx, cy = (rc.l + rc.r) // 2, (rc.t + rc.b) // 2
    ax = int(cx * 65535 / max(1, u.GetSystemMetrics(0) - 1))
    ay = int(cy * 65535 / max(1, u.GetSystemMetrics(1) - 1))
    for flags in (0x0002, 0x0004, 0x0008):  # move, down, up（ABSOLUTE）
        i = IN()
        i.type = 0
        i.mi.dx, i.mi.dy = ax, ay
        i.mi.dwFlags = flags | 0x8000
        u.SendInput(1, ctypes.byref(i), ctypes.sizeof(IN))


def _send_tab():
    import ctypes

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.c_ulonglong)]

    class INPUT(ctypes.Structure):
        class _U(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT)]

        _anonymous_ = ("u",)
        _fields_ = [("type", ctypes.c_ulong), ("u", _U)]

    for flag in (0, 2):  # tab vk=0x09
        i = INPUT()
        i.type = 1
        i.ki.wVk = 0x09
        i.ki.dwFlags = flag
        ctypes.windll.user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(INPUT))


def setup_word():
    import comtypes.client

    word = comtypes.client.CreateObject("Word.Application")
    word.Visible = True
    word.Documents.Add()
    h = wait_window("OpusApp")
    force_foreground(h)
    time.sleep(1.5)
    _click_center(h)  # click 落文檔區確保編輯元素攞 focus
    time.sleep(0.8)

    def quit():
        try:
            word.Quit()
        except Exception:
            pass

    p = word
    p.kill = quit  # type: ignore[attr-defined]
    return p


def main() -> int:
    results = {}
    results["Notepad"] = run_case("Notepad", setup_notepad)
    time.sleep(1.0)
    results["瀏覽器(Edge textarea)"] = run_case("瀏覽器(Edge textarea)", setup_edge)
    time.sleep(1.0)
    try:
        results["Word"] = run_case("Word", setup_word)
    except Exception as e:  # noqa: BLE001
        print(f"Word｜FAIL｜啟動異常 {e!r}")
        results["Word"] = False
    print("WeChat｜N/A｜開發機未裝 → 目標機用戶側補測")
    ok = all(results.values())
    print("SUMMARY", {k: int(v) for k, v in results.items()}, "ALLPASS" if ok else "SOMEFAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
