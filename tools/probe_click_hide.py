"""Live probe：用戶投訴「Chrome 撳唔需要嘅地方波波唔消失」。
程序化 click：搜尋欄→頁面空白→搜尋欄，檢查 FocusSentinel 決策序列。
"""
import ctypes
import sys
import time
from ctypes import wintypes

sys.path.insert(0, ".")
import uiautomation as auto  # noqa: E402

from pcinput.focus import FocusSentinel  # noqa: E402

u = ctypes.windll.user32
LEFTDOWN, LEFTUP = 0x0002, 0x0004
events: list = []


def cb(info, host, hard):
    if info is not None:
        events.append(("EDIT", info.control_type, info.host, (info.title or "")[:20]))
    else:
        events.append(("LEAVE", host, hard))


def click(x, y):
    u.SetCursorPos(int(x), int(y))
    time.sleep(0.25)
    u.mouse_event(LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.05)
    u.mouse_event(LEFTUP, 0, 0, 0, 0)


def find_chrome():
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum(h, lparam):
        if u.IsWindowVisible(h):
            cls = ctypes.create_unicode_buffer(256)
            u.GetClassNameW(h, cls, 256)
            r = wintypes.RECT()
            u.GetWindowRect(h, ctypes.byref(r))
            if cls.value == "Chrome_WidgetWin_1" and (r.right - r.left) > 800 \
                    and (r.bottom - r.top) > 500:
                found.append((h, r))
        return True

    u.EnumWindows(enum, 0)
    return found[0] if found else (0, None)


def find_box(r):
    """ControlFromPoint 掃頁面頂欄中間（YouTube 搜尋欄喺頂中間），向上搵
    ComboBox/Edit/SplitButton。"""
    for x in list(range(r.left + 1300, r.left + 2200, 150)) + \
            list(range(r.right - 300, r.right - 900, -150)):
        for y in (r.top + 140, r.top + 170, r.top + 200):
            try:
                el = auto.ControlFromPoint(x, y)
            except Exception:
                el = None
            if el is None:
                continue
            c = el
            for _ in range(6):
                try:
                    ct = int(c.ControlType)
                except Exception:
                    break
                if ct in (50003, 50004, 50031):
                    bb = c.BoundingRectangle
                    if bb.right - bb.left > 100:
                        return c
                try:
                    c = c.GetParentControl()
                except Exception:
                    break
                if c is None:
                    break
    return None


def main():
    h, r = find_chrome()
    if not h:
        print("NO CHROME WINDOW")
        return 1
    box = find_box(r)
    if box is None:
        print("NO SEARCH BOX ON PAGE（Chrome 唔喺有搜尋欄嘅頁？）")
        return 1
    bb = box.BoundingRectangle
    cx, cy = (bb.left + bb.right) // 2, (bb.top + bb.bottom) // 2
    # tab strip 空白位：非編輯、唔會導航、UIA 輕（避開 DOM provider 企埋）
    body_x, body_y = r.left + 600, r.top + 15
    print(f"chrome hwnd={h} box=({cx},{cy}) body=({body_x},{body_y})")
    fs = FocusSentinel(cb)
    fs.start()
    time.sleep(0.6)
    print("-- click search box --")
    click(cx, cy)
    time.sleep(1.3)
    print("-- click page 空白 --")
    click(body_x, body_y)
    time.sleep(1.3)
    print("-- click search box again --")
    click(cx, cy)
    time.sleep(1.3)
    # 用戶 bug：撳 box 內右邊（X/placeholder Text 上面）→ 命中測試報非 edit
    # → 之前會假收起；而家 rect inside 兜底應該唔郁
    leave_before = sum(1 for e in events if e[0] == "LEAVE")
    print("-- click search box 內右邊（icon 位）--")
    click(bb.right - 15, cy)
    time.sleep(1.3)
    leave_after = sum(1 for e in events if e[0] == "LEAVE")
    fs.stop()
    time.sleep(0.3)
    for e in events:
        print(e)
    show1 = any(e[0] == "EDIT" for e in events)
    leave = [e for e in events if e[0] == "LEAVE" and e[2]]
    idx_edit = next((i for i, e in enumerate(events) if e[0] == "EDIT"), -1)
    idx_leave = next((i for i, e in enumerate(events) if e[0] == "LEAVE"), -1)
    show2 = any(e[0] == "EDIT" for i, e in enumerate(events)
                if i > (idx_leave if idx_leave >= 0 else 10**9))
    ok = (show1 and leave and idx_leave > idx_edit and show2
          and leave_after == leave_before)
    print("RESULT", "ok" if ok else "FAIL",
          f"(show1={show1} leaveHard={bool(leave)} order={idx_edit}<{idx_leave} "
          f"show2={show2} iconClickNoLeave={leave_after == leave_before})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
