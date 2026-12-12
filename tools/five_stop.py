"""五站跨 app 波波跟手測試：Word → DSH 瀏覽器 → WhatsApp → 桌面 → 返 Word。
用：先起 VoxType（源碼或打包），再跑本腳本，然後睇 log 序列。
Word popups 准許（用戶規則：測試唔准用 Notepad）。"""
import ctypes
import ctypes.wintypes as wt
import time

ctypes.windll.ole32.CoInitialize(None)
import comtypes.client  # noqa: E402
import uiautomation as auto  # noqa: E402

auto.SetGlobalSearchTimeout(3)
u = ctypes.windll.user32


def click_at(x, y):
    u.SetCursorPos(x, y)
    u.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.05)
    u.mouse_event(0x0004, 0, 0, 0, 0)


def alt_tab():
    """真·前景切換（SetForegroundWindow 俾 Windows foreground lock 擋實錄）"""
    u.keybd_event(0x0A4, 0, 0, 0)
    u.keybd_event(0x09, 0, 0, 0)
    time.sleep(0.1)
    u.keybd_event(0x09, 0, 2, 0)
    u.keybd_event(0x0A4, 0, 2, 0)
    time.sleep(0.6)


word = comtypes.client.CreateObject("Word.Application")
word.Visible = True
wdoc = word.Documents.Add()
time.sleep(2.5)
hw = u.FindWindowW("OpusApp", None)
u.SetForegroundWindow(hw)
time.sleep(0.8)
rc = wt.RECT()
u.GetWindowRect(hw, ctypes.byref(rc))
click_at((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
time.sleep(2.5)
print("T1 word", time.strftime("%H:%M:%S"))

dsh = auto.WindowControl(searchDepth=1, ClassName="Chrome_WidgetWin_1",
                         Name="VoxType — DeepSeek Harness - Google Chrome")
dsh.Exists(3)
alt_tab()  # Word → DSH（真鍵盤切換）
time.sleep(0.7)
box = dsh.EditControl(searchDepth=15)
if box.Exists(3):
    box.Click()
time.sleep(2.5)
print("T2 dsh", time.strftime("%H:%M:%S"))


def _bb_bottom(c):
    try:
        b = c.BoundingRectangle
        return b.bottom if (b and b.bottom > b.top > 0) else 0
    except Exception:
        return 0


wa = auto.WindowControl(searchDepth=1, ClassName="WinUIDesktopWin32WindowClass")
if wa.Exists(3):
    u.SetForegroundWindow(wa.NativeWindowHandle)
    time.sleep(0.7)
    cw = wa.PaneControl(ClassName="Chrome_WidgetWin_1", searchDepth=6)
    doc = auto.ControlFromHandle(cw.NativeWindowHandle)
    edits = []

    def _collect(c, d=0, n=None):
        if n is None:
            n = [0]
        if d > 22 or n[0] > 1500 or len(edits) > 30:
            return
        try:
            if c.ControlTypeName == "EditControl":
                edits.append(c)
        except Exception:
            return
        n[0] += 1
        for ch in c.GetChildren():
            _collect(ch, d + 1, n)

    # 搵最底可見 Edit（訊息輸入框）—唔好 click 搜尋欄/清單
    _collect(doc)
    vis = [c for c in edits if 0 < _bb_bottom(c) < 1440]
    vis.sort(key=_bb_bottom)
    if vis:
        vis[-1].Click()
    time.sleep(1.8)
    # 頭先可能 click 咗對話清單（開咗對話先有訊息輸入框）：再搵一次
    edits.clear()
    _collect(doc)
    vis2 = [c for c in edits if 0 < _bb_bottom(c) < 1440]
    vis2.sort(key=_bb_bottom)
    if vis2:
        vis2[-1].Click()
else:
    print("T3 skip（WhatsApp 窗口唔喺）")
time.sleep(2.5)
print("T3 whatsapp", time.strftime("%H:%M:%S"))

# T4 桌面：Win+M 全部縮細（keyboard 唔俾 foreground lock 擋）→ 桌面真前景
u.keybd_event(0x5B, 0, 0, 0)
u.keybd_event(0x4D, 0, 0, 0)
time.sleep(0.05)
u.keybd_event(0x4D, 0, 2, 0)
u.keybd_event(0x5B, 0, 2, 0)
time.sleep(0.8)
click_at(1700, 400)
time.sleep(2.5)
print("T4 desktop", time.strftime("%H:%M:%S"))

alt_tab()  # 桌面 → 返上個窗口（Chrome DSH）
time.sleep(1.0)
rc2 = wt.RECT()
u.GetWindowRect(dsh.NativeWindowHandle, ctypes.byref(rc2))
click_at((rc2.left + rc2.right) // 2, (rc2.top + rc2.bottom) // 2)  # page body
time.sleep(2.0)
print("T5a body", time.strftime("%H:%M:%S"))
click_at((rc2.left + rc2.right) // 2, rc2.top + 90)  # 網址欄位置（toolbar 帶）
time.sleep(3.2)
print("T5b back word", time.strftime("%H:%M:%S"))

wdoc.Close(False)
word.Quit()
