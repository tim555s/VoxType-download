"""focus.py 測試：edit 偵測純函數＋真 Notepad 整合（hook 收事件）。"""
import subprocess
import time

from pcinput.focus import (
    CONTROL_DOCUMENT,
    CONTROL_EDIT,
    CONTROL_SPINNER,
    FocusSentinel,
    is_edit_control,
    monitor_work_rect,
)


def test_is_edit_control_table():
    assert is_edit_control(CONTROL_EDIT) is True
    assert is_edit_control(CONTROL_DOCUMENT) is True
    assert is_edit_control(CONTROL_SPINNER) is True
    assert is_edit_control(50026) is False  # Button


def test_monitor_work_rect_for_window():
    import ctypes

    hwnd = ctypes.windll.user32.GetDesktopWindow()
    x, y, w, h = monitor_work_rect(hwnd)
    assert w > 500 and h > 400  # 起碼細過完整螢幕都得有實際大細
    assert 0 <= x <= 4000 and 0 <= y <= 4000


def _wait_foreground(pid, timeout=8.0):
    """等 pid 嘅 top-level 視窗出嚟，再 SetForegroundWindow 俾佢（測試要確定 focus 去向）。"""
    import ctypes
    from ctypes import wintypes

    u = ctypes.windll.user32

    def find():
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _):
            pid_ = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_))
            if pid_.value == pid and u.IsWindowVisible(hwnd):
                found.append(hwnd)
            return True

        u.EnumWindows(cb, 0)
        return found[0] if found else None

    deadline = time.time() + timeout
    while time.time() < deadline:
        hwnd = find()
        if hwnd:
            _force_foreground(hwnd)
            return hwnd
        time.sleep(0.2)
    return None


def _force_foreground(hwnd):
    """跨過 Windows foreground 限制：ALT 事件＋AttachThreadInput 先 SetForegroundWindow。"""
    import ctypes

    u = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    fg = u.GetForegroundWindow()
    fg_tid = u.GetWindowThreadProcessId(fg, None)
    cur_tid = kernel32.GetCurrentThreadId()
    u.keybd_event(0x12, 0, 0, 0)          # ALT down
    u.keybd_event(0x12, 0, 2, 0)          # ALT up
    u.AttachThreadInput(cur_tid, fg_tid, True)
    u.SetForegroundWindow(hwnd)
    u.AttachThreadInput(cur_tid, fg_tid, False)


def _wait_foreground_class(wclass, timeout=8.0):
    """Win11 新版 notepad 係 store app（pid 唔 match），用 window class 搵佢。"""
    import ctypes

    u = ctypes.windll.user32
    deadline = time.time() + timeout
    while time.time() < deadline:
        hwnd = u.FindWindowW(wclass, None)
        if hwnd:
            _force_foreground(hwnd)
            return hwnd
        time.sleep(0.2)
    return None


def _sentinel_events_word():
    """用戶禁開記事簿 → sentinel 嘅 edit 偵測改用 Word（完咗清乾淨）。"""
    import comtypes.client
    import subprocess as sp

    def _word_pids():
        out = sp.run(["tasklist", "/FI", "IMAGENAME eq WINWORD.EXE", "/FO", "CSV", "/NH"],
                     capture_output=True, text=True).stdout
        s = set()
        for ln in out.splitlines():
            p = ln.strip().split('","')
            if len(p) >= 2 and p[0].strip('"') == "WINWORD.EXE":
                try:
                    s.add(int(p[1]))
                except ValueError:
                    pass
        return s

    events = []

    def cb(info, host=0, hard=False):
        events.append(info)

    was = bool(_word_pids())
    word = comtypes.client.CreateObject("Word.Application")
    word.Visible = True
    doc = word.Documents.Add()
    sentinel = FocusSentinel(on_edit_focus=cb)
    sentinel.start()
    calc = None
    try:
        import ctypes
        u = ctypes.windll.user32
        deadline = time.time() + 12
        hwnd = 0
        while time.time() < deadline:
            hwnd = u.FindWindowW("OpusApp", None)
            if hwnd:
                break
            time.sleep(0.3)
        assert hwnd, "word 未出嚟"
        _force_foreground(hwnd)
        try:
            word.ActiveWindow.ActivePane.SetFocus()
        except Exception:
            pass
        deadline = time.time() + 10
        got_edit = None
        while time.time() < deadline:
            try:
                _force_foreground(hwnd)
            except Exception:
                pass
            eds = [e for e in events if e is not None]
            if eds:
                got_edit = eds[-1]
                break
            time.sleep(0.3)
        # 轉桌面做前景（Progman 清單 focus 必非 edit）→ 應該報 None
        # （charmap 本身有 "Go to:" Edit，新模型會正確當輸入位，唔再用佢）
        calc = subprocess.Popen(["charmap.exe"])
        _wait_foreground(calc.pid)
        import ctypes as _ct
        progman = _ct.windll.user32.FindWindowW("Progman", None)
        if progman:
            _force_foreground(progman)
        deadline = time.time() + 8
        got_none = False
        while time.time() < deadline:
            if any(e is None for e in events):
                got_none = True
                break
            time.sleep(0.2)
    finally:
        sentinel.stop()
        try:
            doc.Close(SaveChanges=0)
            if not was:
                word.Quit()
        except Exception:
            pass
        deadline = time.time() + 3
        while time.time() < deadline and _word_pids():
            time.sleep(0.3)
        for p in (calc,):
            if p is not None and p.poll() is None:
                p.kill()
    return got_edit, got_none


def test_word_focus_detected_and_cleared():
    got_edit, got_none = _sentinel_events_word()
    assert got_edit is not None, "未偵測到 Word 輸入位 focus"
    assert is_edit_control(got_edit.control_type)
    assert got_edit.hwnd != 0
    assert got_none, "Notepad 收埋之後未報 focus 離開（None）"


# ---- WhatsApp/WinUI3+WebView2：GetFocusedControl 淨係報宿主 Pane → proxy ----
class _FakeCtl:
    def __init__(self, ct, cls="", kids=(), focus=False, name="", nh=0):
        self.ControlType = ct
        self.ClassName = cls
        self.HasKeyboardFocus = focus
        self.Name = name
        self.NativeWindowHandle = nh
        self._kids = list(kids)

    def GetChildren(self):
        return list(self._kids)

    def GetParentControl(self):
        return None

    def PaneControl(self, **kw):
        class _NoSub:
            NativeWindowHandle = 0

            def Exists(self, maxSearchSeconds=0):
                return False
        return _NoSub()


def _proxy_sentinel():
    from pcinput.focus import FocusSentinel
    return FocusSentinel(on_edit_focus=lambda *a, **k: None)


def test_webview_proxy_finds_dom_edit_behind_pane():
    # WhatsApp 實測結構：SiteBridge Pane → Chrome_WidgetWin_1 → DOM Edit(focus)
    sent = _proxy_sentinel()
    pane = _FakeCtl(50033, "Microsoft.UI.Content.DesktopChildSiteBridge", nh=555, kids=[
        _FakeCtl(50033, "Chrome_WidgetWin_1", nh=1234, kids=[
            _FakeCtl(50020, name="WhatsApp"),
            _FakeCtl(50004, focus=True, name="搜尋或開始新對話"),
        ]),
    ])
    info = sent._webview_island_proxy(pane)
    assert info is not None
    assert info.control_type == 50004 and info.host == 555
    assert info.title == "搜尋或開始新對話"


def test_webview_proxy_focus_not_edit_returns_none():
    sent = _proxy_sentinel()
    pane = _FakeCtl(50033, "Microsoft.UI.Content.DesktopChildSiteBridge", kids=[
        _FakeCtl(50007, focus=True, name="其中一個對話"),  # ListItem
    ])
    assert sent._webview_island_proxy(pane) is None


def test_webview_proxy_ignores_normal_pane():
    sent = _proxy_sentinel()
    assert sent._webview_island_proxy(_FakeCtl(50033, "Shell_TrayWnd")) is None


def test_is_native_edit_host():
    """Word 等原生 app 嘅 inner Document 判定：編輯細窗=True；網頁宿主/無效=False"""
    sent = _proxy_sentinel()
    assert sent._is_native_edit_host(0) is False       # 冇 hwnd
    assert sent._is_native_edit_host(0x7FFF0000) is False  # 唔存在嘅 hwnd
    # 真hwnd：用 while 視窗（Progman）做样本—唔係 webish → True
    import ctypes
    fg = ctypes.windll.user32.FindWindowW("Progman", None)
    assert sent._is_native_edit_host(fg) is True


def test_is_web_editable_player_signature_rejected():
    """用戶 12-07 三課全部即場 UIA 拆頂實錄：
    - 播放器外殼 ct=50026 focusable=True Role=20（撳播放波波彈出）；
    - 開住嘅留言 editor 都係 ct=50026 focusable=True **Role=20**
      cls=style-scope yt-formatted-string name=新增留言…（Role 分唔到！）；
    - uiautomation 冇 IsTextPatternAvailable 屬性（用錯 API 全部誤拒）。
    契約：特徵字（video/player/播放器…）黑名單拒播放器；其餘可 focus 容器
    照舊當編輯島（留言欄／Notion／維基照過）。"""
    from pcinput.focus import FocusSentinel

    class FakePat:
        def __init__(self, role):
            self.Role = role

    class FakeCtl:
        def __init__(self, ct, focusable=False, role=20, cls="", name=""):
            self.ControlType = ct
            self.IsKeyboardFocusable = focusable
            self.ClassName = cls
            self.Name = name
            self._role = role

        def GetLegacyIAccessiblePattern(self):
            return FakePat(self._role)

    f = FocusSentinel._is_web_editable
    # 播放器外殼（11:23 實錄特徵）：可 focus Group 但 cls/name 帶 video/player → 拒
    assert f(FakeCtl(50026, focusable=True,
                     cls="html5-video-player ytp-transparent",
                     name="YouTube 影片播放器")) is False
    assert f(FakeCtl(50026, focusable=True, cls="video-stream html5-main-video")) is False
    # 留言 editor（12:0x 實錄：Role=20 都照過—冇播放器特徵）
    assert f(FakeCtl(50026, focusable=True, role=20,
                     cls="style-scope yt-formatted-string",
                     name="新增留言…")) is True
    # ROLE_SYSTEM_TEXT(0x2A) 明確可編輯 → 過
    assert f(FakeCtl(50020, focusable=True, role=0x2A)) is True
    # STATICTEXT(41) 標籤 → 拒
    assert f(FakeCtl(50020, focusable=True, role=41)) is False
    # 唔可 focus 嘅普通 div → 拒
    assert f(FakeCtl(50026, focusable=False, cls="yt-formatted-string")) is False
    # Button／Edit 本身唔經呢條數（由 is_edit_control 處理）
    assert f(FakeCtl(50000, focusable=True, role=0x2A)) is False
    # Legacy pattern 攞唔到（炸）→ 冇特徵就保守當島（舊行為）
    class NoPat(FakeCtl):
        def GetLegacyIAccessiblePattern(self):
            raise OSError("UIA 閂緊")
    assert f(NoPat(50026, focusable=True, cls="yt-formatted-string")) is True


def test_same_root_hold_survives_dead_edit_hwnd():
    """用戶 14:55「多程式切換／rename 時波波失靈」實錄 14:49：Explorer/桌面
    rename 編輯窗拆舊重建（hwnd 10487260→7538082）＋切換瞬間 focus 返容器
    → 舊保護用已死 hwnd 查主人窗（GetAncestor 返 0）失效 → flicker 失靈。
    _same_root_hold 必須退回判決時記低嘅 host；跨窗口（真轉咗程式）照樣擋。"""
    import ctypes

    from pcinput.focus import EditInfo, FocusSentinel

    u = ctypes.windll.user32
    progman = u.FindWindowW("Progman", None)
    tray = u.FindWindowW("Shell_TrayWnd", None)
    assert progman and tray
    s = FocusSentinel(on_edit_focus=lambda i, h=0: None)
    # 死 hwnd（從未存在）＋生 host：主人窗仍係前景 → 要 hold 住唔收波波
    dead = EditInfo(hwnd=0x7FFF_FFFE, title="", control_type=50004,
                    host=progman)
    assert s._same_root_hold(dead, progman) is True
    # 前景已轉去第二個程式 → 唔 hold（真離開，照收）
    assert s._same_root_hold(dead, tray) is False
    # 完全冇 host／hwnd 可錨 → 唔 hold（保守放行比 fallback 判）
    ghost = EditInfo(hwnd=0, title="", control_type=50004, host=0)
    assert s._same_root_hold(ghost, progman) is False

