"""焦點哨兵：WinEventHook(EVENT_OBJECT_FOCUS) ＋ UIA 判「呢家唔喺可編輯控件」。

回調線程淨係入佇列；UIA 查詢喺獨立線程（UIA 唔可以喺 hook 回調度乱搞）。
自己程序嘅視窗用 WINEVENT_SKIPOWNPROCESS 原生跳過（圓球唔會觸發自己）。
"""
from __future__ import annotations

import ctypes
import logging
import os
import queue
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Optional

EVENT_OBJECT_FOCUS = 0x8005
EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
WM_QUIT = 0x0012

# 滑鼠低層 hook：用戶要求「撳落去嗰一刻」判斷需唔需要波波（focus 事件靠唔住）
WH_MOUSE_LL = 14
WM_LBUTTONUP = 0x0202
HC_ACTION = 0

# UIA ControlType id（官方 id：ComboBox=50003、Spinner=50016、SplitButton=50031
# ——之前當錯 50031/50034 係 combobox/spinner，YouTube 網頁搜尋欄（ComboBox）
# 一直唔被認做輸入位，呢個先係「搜索欄波唔出」嘅元兇）
CONTROL_EDIT = 50004
CONTROL_DOCUMENT = 50030
CONTROL_COMBOBOX = 50003
CONTROL_SPINNER = 50016
CONTROL_SPLITBUTTON = 50031
_EDIT_TYPES = frozenset({CONTROL_EDIT, CONTROL_DOCUMENT, CONTROL_COMBOBOX,
                         CONTROL_SPINNER, CONTROL_SPLITBUTTON})

user32 = ctypes.windll.user32


def is_edit_control(control_type: int) -> bool:
    return control_type in _EDIT_TYPES


@dataclass
class EditInfo:
    hwnd: int
    title: str
    control_type: int
    host: int = 0  # 控件向上搵到嘅第一個原生窗口（Chromium 控件 hwnd=0 時識別邊個 app）


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
        ("hwndFocus", ctypes.c_uint64), ("hwndActive", ctypes.c_uint64),
        ("hwndCapture", ctypes.c_uint64), ("hwndMenuOwner", ctypes.c_uint64),
        ("hwndMoveSize", ctypes.c_uint64), ("hwndCaret", ctypes.c_uint64),
        ("rcCaret", wintypes.RECT),
    ]


# 獨立 user32 實例：自己 set restype，唔影響 inject.py 嗰份（避開 hwnd 64 位截斷）
_U32 = ctypes.CDLL("user32.dll")
_U32.GetForegroundWindow.restype = ctypes.c_uint64
_U32.GetWindowThreadProcessId.restype = wintypes.UINT
_U32.GetWindowThreadProcessId.argtypes = [ctypes.c_uint64, ctypes.c_void_p]
_U32.GetAncestor.restype = ctypes.c_uint64
_U32.GetAncestor.argtypes = [ctypes.c_uint64, ctypes.c_uint]
_U32.GetGUIThreadInfo.restype = wintypes.BOOL
_U32.GetGUIThreadInfo.argtypes = [wintypes.UINT, ctypes.c_void_p]
_U32.GetCursorPos.restype = wintypes.BOOL
_U32.GetCursorPos.argtypes = [ctypes.c_void_p]
_U32.GetClassNameW.restype = ctypes.c_int
_U32.GetClassNameW.argtypes = [ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
_U32.WindowFromPoint.restype = ctypes.c_uint64
_U32.WindowFromPoint.argtypes = [wintypes.POINT]
GA_ROOT = 3


def _safe_ct(c) -> int:
    try:
        return int(c.ControlType)
    except Exception:
        return -1


def _safe_cls(c) -> str:
    try:
        return c.ClassName or ""
    except Exception:
        return "?"


def _safe_name(c) -> str:
    try:
        return c.Name or ""
    except Exception:
        return "?"


def safe_element_from_point(auto, x: int, y: int, timeout: float = 1.5):
    """UIA ControlFromPoint 帶 timeout（Chromium provider 有陣時企埋）。
    用嚟喺 click 嗰一刻判「撳落嘅地方係咪輸入位」— UIA focus 靠唔住
    （Chromium click 走 body 之後 DOM focus 照留喺舊 input）。"""
    box = {}

    def worker():
        try:
            box["c"] = auto.ControlFromPoint(x, y)
        except Exception as e:  # noqa: BLE001
            box.setdefault("e", e)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f"ControlFromPoint 超過 {timeout}s 冇回")
    if "e" in box:
        raise box["e"]
    return box.get("c")


def _hx(x) -> int:
    """hwnd → 無正負問題嘅 64 位整數。"""
    try:
        return int(x) & 0xFFFFFFFFFFFFFFFF
    except (TypeError, ValueError):
        return 0


def monitor_work_rect(hwnd: int) -> tuple[int, int, int, int]:
    """focus 視窗所屬螢幕嘅工作區 (x, y, w, h)（taskbar 自動 count 咗走）。"""
    hmon = user32.MonitorFromWindow(wintypes.HWND(int(hwnd)), 2)  # MONITOR_DEFAULTTONEAREST
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(mi)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        # fallback：桌面 window rect
        r = wintypes.RECT()
        user32.GetWindowRect(wintypes.HWND(user32.GetDesktopWindow()), ctypes.byref(r))
        return r.left, r.top, r.right - r.left, r.bottom - r.top
    r = mi.rcWork
    return r.left, r.top, r.right - r.left, r.bottom - r.top


WinEventProcType = ctypes.WINFUNCTYPE(
    None,
    ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
)

MOUSEPROC = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p,
)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, MOUSEPROC,
                                     wintypes.HINSTANCE, wintypes.DWORD]
user32.CallNextHookEx.restype = ctypes.c_long
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int,
                                  ctypes.c_uint, ctypes.c_void_p]
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]


def safe_focused(auto, timeout: float = 2.0):
    """GetFocusedControl 帶 timeout：Chromium UIA provider 有陣時俽低成個
    呼叫（唔拋異形），查詢線程會死咗 — worker 線程去跑，2 秒返唔到就
    TimeoutError（worker 之後自己收工，唔會累積）。inject 都共用呢個。"""
    box = {}

    def worker():
        try:
            box["c"] = auto.GetFocusedControl()
        except Exception as e:  # noqa: BLE001
            box.setdefault("e", e)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f"GetFocusedControl 超過 {timeout}s 冇回（UIA 俽低）")
    if "e" in box:
        raise box["e"]
    return box["c"]


class FocusSentinel:
    def __init__(self, on_edit_focus: Callable[..., None]):
        # callback(info, focus_host)：info=None 時 focus_host 係而家 focus 緊嘅
        # 頂層窗口（用嚟分辨「同窗口內 focus 震盪」定真係離開咗個 app）
        self._on_edit_focus = on_edit_focus
        self._q: queue.Queue[int] = queue.Queue()
        self._hook_thread: Optional[threading.Thread] = None
        self._query_thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._last_key: Optional[tuple] = None  # 上次報過嘅輸入位（去重用）
        self._last_info: Optional[EditInfo] = None
        self._hook = None
        self._fg_hook = None
        self._cb_ref = None  # 一定要 hold 住 callback，否則 GC 之後 hook 變殭屍
        self._fg_cb_ref = None
        self._mouse_hook = None
        self._mouse_cb_ref = None

    # ---- hook 線程 ----
    def _proc(self, hHook, event, hwnd, idObject, idChild, tid, t):
        if hwnd:
            self._q.put(int(ctypes.cast(hwnd, ctypes.c_void_p).value or 0))

    def _fg_proc(self, hHook, event, hwnd, idObject, idChild, tid, t):
        # 前景窗口換咗：入隊 -1 sentinel → 查詢線程即刻做一次判決
        self._q.put(-1)

    def _mouse_proc(self, nCode, wParam, lParam):
        # 低層 hook 一定要快：淨係將「左鍵撳咗」入隊，判斷喺查詢線程做
        if nCode == HC_ACTION and int(wParam) == WM_LBUTTONUP:
            self._q.put(0)
        return user32.CallNextHookEx(self._mouse_hook, nCode, wParam, lParam)

    def _hook_loop(self) -> None:
        self._cb_ref = WinEventProcType(self._proc)
        self._hook = user32.SetWinEventHook(
            EVENT_OBJECT_FOCUS, EVENT_OBJECT_FOCUS, None, self._cb_ref,
            0, 0, WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS,
        )
        logging.getLogger("pcinput").info("焦點 hook 註冊：%s", bool(self._hook))
        # 前景切換 hook（新模型：換窗＝一次零滯後判決；Alt+Tab 返輸入位波波
        # 即刻出、Alt+Tab 走即刻收，全靠 hwndFocus 唔食 UIA 滞後）
        try:
            self._fg_cb_ref = WinEventProcType(self._fg_proc)
            self._fg_hook = user32.SetWinEventHook(
                EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None,
                self._fg_cb_ref, 0, 0,
                WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS)
            logging.getLogger("pcinput").info("前景切換 hook 註冊：%s",
                                              bool(self._fg_hook))
        except Exception:
            logging.getLogger("pcinput").warning("前景切換 hook 失敗",
                                                 exc_info=True)
        # 滑鼠 LL hook（用戶要求）：每次 left click up 即刻 force 重新判斷一次
        try:
            self._mouse_cb_ref = MOUSEPROC(self._mouse_proc)
            self._mouse_hook = user32.SetWindowsHookExW(
                WH_MOUSE_LL, self._mouse_cb_ref, None, 0)
            logging.getLogger("pcinput").info("滑鼠 click hook 註冊：%s",
                                              bool(self._mouse_hook))
        except Exception:
            logging.getLogger("pcinput").warning("滑鼠 click hook 失敗", exc_info=True)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
            if self._stop.is_set():
                break
        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
        if self._fg_hook:
            user32.UnhookWindowsHookEx(self._fg_hook)
        if self._mouse_hook:
            user32.UnhookWindowsHookEx(self._mouse_hook)

    # ---- UIA 查詢線程 ----
    def _query_loop(self) -> None:
        # 註：comtypes 直接綁 UIAutomationCore 喺呢部機全 E_NOTIMPL（typelib vtable 錯位），
        # 用戰鬥測試過嘅 uiautomation 庫做 UIA 客戶端。
        log = logging.getLogger("pcinput")
        try:
            # UIA 需要本線程 COM 初始化（以前靠 pythonnet 順帶做咗；v2 要自己做）
            ctypes.windll.ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
            import uiautomation as auto
            log.info("UIA 查詢線程就緒")
        except Exception:
            log.error("UIA import 失敗（焦點偵測失效）", exc_info=True)
            return

        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=3.0)
            except queue.Empty:
                continue  # 冇事件＝唔查（用戶投訴網頁週期性變重：舊版每 3 秒兜底查）
            kind = item  # 0=click、-1=前景切換、其他=focus 事件 hwnd
            from_click = kind == 0
            switched = kind == -1
            # 突發合拼：撳一次網頁會噴一串焦點事件—吞晒先至查一次
            while True:
                try:
                    it2 = self._q.get_nowait()
                except queue.Empty:
                    break
                if it2 == 0:
                    from_click = True
                elif it2 == -1 and not from_click:
                    switched = True
            if from_click:
                time.sleep(0.15)  # 俾 target 處理緊 click，hwndFocus 先落地
            elif kind != -1:
                time.sleep(0.12)  # focus 事件等 DOM 轉穩
            try:
                self._judge(auto, from_click or switched, from_click)
            except Exception as e:  # noqa: BLE001
                log.debug("judge 異常：%s", e)

    # ---- 判決核心（用戶 2026-12-05 新模型：『換個思路：用鼠標按下檢測，
    # 撳入輸入框→出波；撳非輸入位→收波』）----
    # 關鍵：click／換窗之後 **Win32 GetGUIThreadInfo 嘅 hwndFocus 權威、零
    # 滯後**（舊版判斷飄忽元兇＝UIA GetFocusedControl 切窗後仲報舊窗控件，
    # 實錄滞後 4 秒）。判決順序：
    #   1) 原生捷徑：hwndFocus 唔係網頁宿主 → 按 hwnd 直接 UIA 查 ControlType
    #      （唔經全域 focus 匯報＝唔會滯後）→ Word/WPS/經典 Edit 一次過搞掂，
    #      舊版成條 Word 誤判鏈（inner document／hit 爬鏈／leave check）連根拔
    #   2) 網頁／島（hwndFocus=RenderWidget/InputSite/XAML）：click 坐標命中測試
    #      優先（Chromium hit 準；DOM focus 唔會跟 click 走—撳 body 照收波）
    #   3) fallback：全域 focus 匯報＋WebView proxy（網頁键盘導航／inner-doc）
    #   click/前景切換 → 判到非輸入位即刻收；純 focus 震盪 → 寧願唔郁
    WEBISH = ("Chrome_", "WebView", "Microsoft.UI", "Windows.UI", "InputSite",
              "Edge", "XamlExplorerHost")

    def _class_of(self, h: int) -> str:
        try:
            buf = ctypes.create_unicode_buffer(256)
            _U32.GetClassNameW(h, buf, 256)
            return buf.value or ""
        except Exception:
            return ""

    def _is_webish(self, h: int) -> bool:
        cls = self._class_of(h)
        return any(w in cls for w in self.WEBISH)

    @staticmethod
    def _fg_focus():
        """(fg_root, hwndFocus, hwndCaret)：前景 top-level ＋ 而家食緊 keyboard
        focus 嘅控件窗 ＋ 閃爍 caret 所在窗。Win32 零滯後—一切判決嘅錨。"""
        fg = _hx(_U32.GetForegroundWindow())
        if not fg:
            return 0, 0, 0
        fg_root = _hx(_U32.GetAncestor(fg, GA_ROOT)) or fg
        tid = _U32.GetWindowThreadProcessId(fg, None)
        gti = _GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(gti)
        fh = 0
        caret = 0
        if _U32.GetGUIThreadInfo(tid, ctypes.byref(gti)):
            if gti.hwndFocus:
                fh = _hx(gti.hwndFocus)
            if gti.hwndCaret:
                caret = _hx(gti.hwndCaret)
        return fg_root, fh, caret

    def _uia_edit_at_hwnd(self, auto, h: int):
        """UIA ControlFromHandle(h)（按 hwnd 直查＝唔經全域 focus 匯報，唔會
        滯後）佢係唔係編輯控件；係→EditInfo（host=所屬 top-level）。"""
        box = {}

        def worker():
            try:
                c = auto.ControlFromHandle(h)
                box["c"] = (int(c.ControlType), c.Name or "")
            except Exception:
                pass

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        t.join(2.0)
        got = box.get("c")
        if not got:
            return None
        ct, name = got
        if ct not in _EDIT_TYPES:
            return None
        return EditInfo(hwnd=h, title=name, control_type=ct,
                        host=_hx(_U32.GetAncestor(h, GA_ROOT)) or h)

    def _same_root_hold(self, li: EditInfo, fg_root: int) -> bool:
        """上次判決嘅輸入位（li）同而家前景（fg_root）係咪同一 top-level。
        Explorer rename 死 hwnd 教訓：hwnd 查唔到就退回判決時記低嘅 host。"""
        root_li = ((_hx(_U32.GetAncestor(li.hwnd, GA_ROOT))
                    if li.hwnd else 0) or li.host or li.hwnd)
        return bool(root_li) and not self._is_webish(root_li) \
            and root_li == fg_root

    def _judge(self, auto, force_hide: bool, from_click: bool = False) -> None:
        """force_hide=True：click 或前景切換（明確離開→非輸入位即刻收波）；
        from_click=True：有鼠標 click—先做 click 坐標命中測試；**純前景切換
        唔做 hit**（cursor 仲留喺舊窗口，hit 會跨窗誤判—測試實錄 00:5x）。
        False：純 focus 事件（caret 震盪寧願唔郁—修『時而出時而唔出』）。"""
        log = logging.getLogger("pcinput")
        fg_root, fh, caret = self._fg_focus()
        log.debug("judge: force=%s fg=%s fh=%s cls=%.30s", force_hide, fg_root,
                  fh, self._class_of(fh) if fh else "-")
        if not fg_root:
            return
        # —— 1) 原生捷徑：hwndFocus 直接判（唔碰 UIA 全域 focus）——
        if fh and not self._is_webish(fh):
            pid = wintypes.DWORD()
            _U32.GetWindowThreadProcessId(fh, ctypes.byref(pid))
            if pid.value == os.getpid():
                return  # 自己程序窗口（orb／選單／錄入框）：唔郁
            info = self._uia_edit_at_hwnd(auto, fh)
            if info is None:
                h = fh  # 兜一級：祖先鏈有編輯窗（Word 中間層細窗）
                for _ in range(6):
                    h = _hx(_U32.GetAncestor(h, 1))  # GA_PARENT
                    if not h or self._is_webish(h):
                        break
                    info = self._uia_edit_at_hwnd(auto, h)
                    if info is not None:
                        break
            if info is None and caret and not self._is_webish(caret):
                # Word 新文檔實錄 00:36：focus=OpusApp 主窗本身，冇編輯細窗
                # —但 **gti.hwndCaret 唔空＝有閃爍插入點＝打得字＝輸入位**
                # （Word/寫字樓/WPS 通殺；終端都有 caret → 口述入 terminal 順帶支援）
                info = EditInfo(hwnd=caret, title="", control_type=CONTROL_EDIT,
                                host=_hx(_U32.GetAncestor(caret, GA_ROOT)) or caret)
                log.info("判決(caret)：%s（hwnd=%s）", self._class_of(caret),
                         info.hwnd)
            if info is not None:
                log.info("判決(原生)：輸入位 %.40s（hwnd=%s）",
                         (info.title or "")[:40] or self._class_of(fh), info.hwnd)
                self._report_show(info, fg_root)
                return
            if info is None and self._last_info and (
                    self._last_info.host or self._last_info.hwnd):
                # 同窗口翻轉保護（Word 實錄 00:38：第一次 click 認到輸入位，
                # 1 秒後再 click caret 瞬間 0／fragment 唔friendly → 差點收波波）：
                # 上次判決係原生輸入位、而家 click 仍然喺同一 top-level → 唔翻轉。
                # Explorer/桌面 rename 實錄 14:49：rename 編輯窗會「拆舊重建」
                # （hwnd 10487260→7538082），舊 hwnd 已死 → GetAncestor 返 0
                # 保護失效 → 波波喺 rename 期間 flicker「完全失靈」。改用判決
                # 時記低嘅 host（top-level 主人窗）做第一手睇。
                if self._same_root_hold(self._last_info, fg_root):
                    return
            # 唔即刻收：落去 3) 俾 UIA 一次機會（桌面/Button 照樣行 3) 判 None 先收）
        # —— 2) 網頁／島：click 坐標命中測試優先（DOM focus 唔跟 click 走）——
        # （淨係真 click 先 hit：前景切換時 cursor 留喺舊窗位置，hit 會跨窗誤判）
        if force_hide and from_click:
            try:
                pt = wintypes.POINT()
                _U32.GetCursorPos(ctypes.byref(pt))
                hit = safe_element_from_point(auto, pt.x, pt.y)
                if hit is not None:
                    hit_host = self._host_of(hit)
                    if not hit_host:
                        # orb／layered 窗口嘅 UIA element 攞唔到 nhwnd（實錄
                        # 00:46：click 中咗自己 orb caption → 冇 skip 誤收波波）
                        try:
                            hit_host = _hx(_U32.WindowFromPoint(
                                wintypes.POINT(pt.x, pt.y)))
                        except Exception:
                            pass
                    if hit_host:
                        pid2 = wintypes.DWORD()
                        _U32.GetWindowThreadProcessId(_hx(hit_host),
                                                      ctypes.byref(pid2))
                        if pid2.value == os.getpid():
                            return  # 撳咗自己 orb／選單：唔郁
                    anc = self._hit_edit_ancestor(hit)
                    if anc is not None:
                        nh = int(anc.NativeWindowHandle or 0)
                        info = EditInfo(hwnd=nh, title=anc.Name or "",
                                        control_type=int(anc.ControlType),
                                        host=self._host_of(anc) or hit_host)
                        log.info("判決(click)：輸入位 %.40s（host=%s）",
                                 info.title, info.host)
                        self._report_show(info, fg_root)
                        return
                    # 命中唔係編輯控件＝可能撳咗輸入位上面嘅 placeholder／
                    # 透明覆蓋層（用戶舊實錄「搜索欄撳落去之後消失」）：用
                    # focus 匯報嘅輸入位矩形覆核—click 坐標喺入面照樣 SHOW
                    rescue = self._focused_edit_at_point(auto, fg_root,
                                                         pt.x, pt.y, hit)
                    if rescue is not None:
                        self._report_show(rescue, fg_root)
                        return
                    # Win32 底層覆核（用戶 14:55「多程式切換時死」）：Explorer
                    # 搜索欄（class=SearchBoxEdit）、Office 內嵌編輯等—UIA hit
                    # 報 Button/Hyperlink／rescue 搵唔到，但 click 位嘅原生窗
                    # class 名含 edit＝真打得字 → 唔好收波波
                    nh = _hx(_U32.WindowFromPoint(wintypes.POINT(pt.x, pt.y)))
                    if nh:
                        ncls = self._class_of(nh).lower()
                        pid3 = wintypes.DWORD()
                        _U32.GetWindowThreadProcessId(_hx(nh),
                                                      ctypes.byref(pid3))
                        if ("edit" in ncls
                                and pid3.value != os.getpid()):
                            log.info("判決(click)：原生編輯窗 %.24s 兜底 SHOW",
                                     self._class_of(nh))
                            self._report_show(
                                EditInfo(hwnd=nh, title="",
                                         control_type=CONTROL_EDIT,
                                         host=_hx(_U32.GetAncestor(nh,
                                                                    GA_ROOT))
                                         or nh),
                                fg_root)
                            return
                    log.info("判決(click)：hit ct=%s cls=%.30s name=%.24s；"
                             "rescue=%s → 收", _safe_ct(hit),
                             _safe_cls(hit), _safe_name(hit),
                             "冇" if rescue is None else "有")
                    self._report_hide(fg_root)
                    return
            except Exception as e:  # noqa: BLE001
                log.debug("click 命中測試失敗：%s（fallback focus 路徑）", e)
        # —— 3) fallback：全域 focus 匯報＋proxy（键盘導航／inner-doc 場景）——
        try:
            ctrl = safe_focused(auto)
        except Exception as e:  # noqa: BLE001
            log.debug("GetFocusedControl 失敗：%s", e)
            return
        ct = int(ctrl.ControlType)
        nhwnd = int(ctrl.NativeWindowHandle or 0)
        title = ctrl.Name or ""
        host = self._host_of(ctrl)
        # 滯後覆核：匯報控件所屬 top-level ≠ 前景 → 舊窗殘影唔敢當輸入位
        if host:
            rr = _hx(_U32.GetAncestor(host, GA_ROOT))
            if rr and rr != fg_root:
                if force_hide:
                    log.info("判決：focus 匯報滯後舊窗（root=%s≠前景 %s）→ 收",
                             rr, fg_root)
                    self._report_hide(fg_root)
                return
        # Document(50030,hwnd=0)＝網頁 body／inner doc：唔可以當 edit 直通
        # （實錄 00:37：瀏覽器 page Document 被當輸入位出波波），要重算
        direct_edit = is_edit_control(ct) and not (
            ct == CONTROL_DOCUMENT and nhwnd == 0)
        info = (EditInfo(hwnd=nhwnd, title=title, control_type=ct, host=host)
                if direct_edit else None)
        if info is None and ct == 50033:  # CONTROL_PANE：WebView2 宿主 → proxy
            info = self._webview_island_proxy(ctrl)
        if info is None and ct == CONTROL_DOCUMENT and nhwnd == 0:
            info = self._info_from_doc(ctrl, title)
            if info is None and host and self._is_native_edit_host(host):
                info = EditInfo(hwnd=0, title=title, control_type=ct, host=host)
        if info is None and self._is_web_editable(ctrl):
            # contenteditable 島做 focus 匯報者（YouTube 留言欄＝Group 可 focus）
            info = EditInfo(hwnd=nhwnd, title=title or (ctrl.Name or ""),
                            control_type=CONTROL_EDIT, host=host)
        if info is not None:
            self._report_show(info, fg_root)
            return
        if force_hide:
            self._report_hide(fg_root)
        # 純 focus 震盪搵唔到輸入位：唔郁（等下次 click／換窗再判）

    def _subtree_focus_info(self, base):
        """喺 base（click 命中控件／其祖先容器）子樹搵 HasKeyboardFocus 控件：
        窗口範圍內嘅 DOM/控件 focus—唔經全域 GetFocusedControl（跨窗會滯後，
        DSH 實錄 00:40：Alt+Tab 入 Chrome 撳輸入框，全域仲報緊舊 Word）。"""
        stack = [(base, 0)]
        seen = 0
        while stack:
            c, d = stack.pop()
            if d > 18 or seen > 1500:
                continue
            try:
                if bool(c.HasKeyboardFocus):
                    ct = int(c.ControlType)
                    nh = int(c.NativeWindowHandle or 0)
                    if ct in _EDIT_TYPES and not (ct == CONTROL_DOCUMENT
                                                  and nh == 0):
                        return EditInfo(hwnd=nh, title=c.Name or "",
                                        control_type=ct,
                                        host=self._host_of(c))
                    if ct == CONTROL_DOCUMENT and nh == 0:
                        return self._info_from_doc(c)
                    if self._is_web_editable(c):
                        return EditInfo(hwnd=nh, title=c.Name or "",
                                        control_type=CONTROL_EDIT,
                                        host=self._host_of(c))
                    return None  # focus 喺子樹但唔係輸入位
            except Exception:
                continue
            seen += 1
            try:
                kids = c.GetChildren()
            except Exception:
                continue
            for ch in reversed(kids):
                stack.append((ch, d + 1))
        return None

    def _focused_edit_at_point(self, auto, fg_root: int, x: int, y: int,
                               hit=None):
        """click 命中唔係編輯控件嘅救援。两层：
        ① click 所在窗口/容器子樹嘅 focus 控件＋坐標喺佢矩形內（placeholder／
           覆蓋層／跨窗匯報滯後場景—窗口範圍錨定，唔信跨窗匯報）
        ② 全域 GetFocusedControl（root 必須＝前景先信）＋坐標矩形覆核"""
        log = logging.getLogger("pcinput")
        # —— ① hit 窗口子樹 ——
        if hit is not None:
            c = hit
            for _ in range(5):  # hit 本身＋向上 4 級容器都試
                info = self._subtree_focus_info(c)
                ok = info is not None and self._point_in_bb(c, x, y)
                log.debug("rescue① 容器 ct=%s cls=%.30s focus=%s inbb=%s",
                          _safe_ct(c), _safe_cls(c),
                          "edit" if info else "冇", ok)
                if ok:
                    log.info("判決(click子樹focus)：輸入位 %.40s → show",
                             (info.title or "")[:40])
                    return info
                try:
                    c = c.GetParentControl()
                except Exception:
                    break
                if c is None:
                    break
        # —— ② 全域匯報＋矩形 ——
        try:
            ctrl = safe_focused(auto)
        except Exception:
            return None
        ct = int(ctrl.ControlType)
        nhwnd = int(ctrl.NativeWindowHandle or 0)
        host = self._host_of(ctrl)
        if host:
            rr = _hx(_U32.GetAncestor(host, GA_ROOT))
            if rr and rr != fg_root:
                return None
        info = (EditInfo(hwnd=nhwnd, title=ctrl.Name or "",
                         control_type=ct, host=host)
                if is_edit_control(ct) and not (ct == CONTROL_DOCUMENT
                                                and nhwnd == 0) else None)
        if info is None and ct == 50033:
            info = self._webview_island_proxy(ctrl)
        if info is None and ct == CONTROL_DOCUMENT and nhwnd == 0:
            info = self._info_from_doc(ctrl, ctrl.Name or "")
        if info is None and self._is_web_editable(ctrl):
            info = EditInfo(hwnd=nhwnd, title=ctrl.Name or "",
                            control_type=CONTROL_EDIT, host=host)
        if info is None:
            return None
        if not self._point_in_bb(ctrl, x, y):
            return None
        log.info("判決(click覆蓋)：坐標喺輸入位 %.40s 內 → show",
                 (info.title or "")[:40])
        return info

    @staticmethod
    def _point_in_bb(ctrl, x: int, y: int) -> bool:
        try:
            bb = ctrl.BoundingRectangle
            if bb is None or not (bb.right > bb.left and bb.bottom > bb.top):
                return False
            m = 6
            return (bb.left - m <= x <= bb.right + m
                    and bb.top - m <= y <= bb.bottom + m)
        except Exception:
            return False

    def _report_show(self, info: EditInfo, fg_root: int) -> None:
        key = (info.hwnd, info.control_type, info.host)
        if key == self._last_key:
            return
        self._last_key = key
        self._last_info = info
        try:
            self._on_edit_focus(info, fg_root or info.host, False)
        except Exception:
            pass

    def _report_hide(self, fg_root: int) -> None:
        if self._last_key is None:
            return  # 已經收咗：唔 spam
        self._last_key = None
        self._last_info = None
        try:
            self._on_edit_focus(None, fg_root, True)
        except Exception:
            pass

    def _webview_island_proxy(self, ctrl):
        """WinUI3＋WebView2 app（WhatsApp／新 Teams／新 Outlook）：DOM 嘅 focus
        元素唔會橋接上 UIA 全域 GetFocusedControl——成個系統淨係報返宿主 Pane
        （Microsoft.UI.Content.DesktopChildSiteBridge）→ 用戶明明撳緊輸入位，
        波波永遠出唔嚟（用戶：『WhatsApp 用唔到精靈球』）。呢度喺 Pane 子樹
        人手搵 HasKeyboardFocus 嘅後代頂替；WebView2 嘅 UIA 子樹會因為呢次查詢
        而被開啟（WhatsApp 實測：搵到 EditControl 50004）。"""
        try:
            cls = ctrl.ClassName or ""
        except Exception:
            return None
        if ("Content.DesktopChildSiteBridge" not in cls
                and "WebView2" not in cls and cls != "InputSiteWindowClass"):
            return None
        # 縮細範圍：搵 RenderWidget（真正 DOM 宿主）做根，其 GetChildren 會
        # 强制 Chromium 展開無障礙樹（DIAG 實錄：淨係入 Chrome_WidgetWin_1 得
        # ~200 節點外殼，DOM focus 睇唔到）
        root = ctrl
        render = 0
        # 用 UIA 樹搵 Chrome_RenderWidgetHostHWND 嘅 nhwnd（WhatsApp 實測：
        # Win32 EnumChildWindows 跨唔過去 Chrome 細窗，UIA 先見到）
        try:
            stack2 = [(ctrl, 0)]
            seen2 = 0
            while stack2 and not render:
                c2, d2 = stack2.pop()
                if d2 > 12 or seen2 > 300:
                    continue
                seen2 += 1
                try:
                    if (c2.ClassName or "") == "Chrome_RenderWidgetHostHWND":
                        render = int(c2.NativeWindowHandle or 0)
                        break
                except Exception:
                    continue
                try:
                    for ch in reversed(c2.GetChildren()):
                        stack2.append((ch, d2 + 1))
                except Exception:
                    continue
        except Exception:
            render = 0
        try:
            if render:
                import uiautomation as _a
                root = _a.ControlFromHandle(render)
            else:
                sub = ctrl.PaneControl(ClassName="Chrome_WidgetWin_1",
                                       searchDepth=6)
                if sub.Exists(maxSearchSeconds=1.5):
                    import uiautomation as _a
                    nh = int(sub.NativeWindowHandle or 0)
                    if nh:
                        root = _a.ControlFromHandle(nh)
        except Exception:
            pass
        stack = [(root, 0)]
        seen = 0
        while stack:
            c, d = stack.pop()
            if d > 18 or seen > 1200:
                continue
            try:
                if bool(c.HasKeyboardFocus):
                    ct2 = int(c.ControlType)
                    if ct2 in _EDIT_TYPES:
                        return EditInfo(hwnd=int(c.NativeWindowHandle or 0),
                                        title=c.Name or "", control_type=ct2,
                                        host=self._host_of(ctrl))
                    import logging as _lg
                    _lg.getLogger("pcinput").info(
                        "DIAG proxy: DOM focus=%s(ct=%s) 唔係輸入位",
                        (c.Name or "")[:30], ct2)
                    return None  # focus 喺 DOM 但唔係輸入位（正文/清單）
            except Exception:
                continue
            seen += 1
            try:
                kids = c.GetChildren()
            except Exception:
                continue
            for ch in reversed(kids):
                stack.append((ch, d + 1))
        import logging as _lg
        _lg.getLogger("pcinput").debug("DIAG proxy: 無 DOM focus 後代（行咗 %s 節點）", seen)
        return None

    @staticmethod
    def _is_native_edit_host(h: int) -> bool:
        """host 細窗係唔係**原生編輯窗**（Word RichEdit、WEdit 呢類）—唔係
        Chromium/WebView2/XAML 嘅網頁宿主。原生編輯窗下嘅 inner Document＝
        真輸入位（打字入正文）；網頁宿主下嘅 inner Document＝body（唔算）。"""
        try:
            buf = ctypes.create_unicode_buffer(256)
            _U32.GetClassNameW(h, buf, 256)
            cls = buf.value
        except Exception:
            return False
        if not cls:
            return False
        webish = ("Chrome_", "WebView", "Microsoft.UI", "Windows.UI",
                  "InputSite", "Edge")
        return not any(w in cls for w in webish)

    @staticmethod
    def _is_web_editable(c) -> bool:
        """網頁 contenteditable 編輯島嘅通用特徵（YouTube 留言欄實錄 01:50：
        element=yt-formatted-string，UIA 暴露做 Group(50026) 唔係 Document）。
        用戶 12-07 三課（全部即場 UIA 拆頂實錄）：
        - 11:23 影片播放器外殼 div 都有 tabindex＝可 focus 嘅 Group →
          「可 focus 容器＝編輯島」舊契約誤判，撳播放／入個站波波彈出；
        - 收紧想用 IsTextPatternAvailable／IsValuePatternAvailable—uiautomation
          **冇呢啲屬性**（AttributeError 被吞＝全部編輯島誤拒，留言欄死）；
        - 12:0x 拆開住嘅留言 editor：ct=50026 focusable=True **Role=20
          (GROUPING)**——同播放器一模一樣（都係 Group＋focusable＋Role20），
          MSAA Role 分唔到兩邊；唯一分別＝特徵字：播放器 cls/name 含
          video/player/播放器，留言欄 cls=yt-formatted-string。
        故契約：Group/Text/Custom＋可 focus 預設當編輯島（舊行為），Role 明
        確係 STATICTEXT(41)/按鈕類就拒；Role=GROUPING(20) 用特徵字黑名單拒
        影片／媒體播放器（video-stream／html5-video-player／EVRVideoHandler）。"""
        try:
            if int(c.ControlType) not in (50020, 50025, 50026):  # Text/Custom/Group
                return False
            if not bool(c.IsKeyboardFocusable):
                return False
            sig = ((c.ClassName or "") + " " + (c.Name or "")).lower()
            if any(k in sig for k in ("video", "player", "播放器", "影片",
                                      "媒體", "media", "audio")):
                return False          # 播放器／媒體外殼：打得 focus 但冇字入
        except Exception:
            return False
        try:
            role = int(c.GetLegacyIAccessiblePattern().Role)
            if role in (41, 0x2A):    # STATICTEXT 拒；ROLE_SYSTEM_TEXT 明確過
                return role == 0x2A
        except Exception:
            pass
        return True

    @staticmethod
    def _doc_kind(ctrl) -> tuple:
        """Document(50030, hwnd=0) 三面（YouTube 留言欄實錄 01:30：contenteditable
        留言框被當 body → 波波唔出）：
          ("edit", anc)   直接父母（或少數級內）有 edit/combobox＝搜尋欄 inner document
          ("island",)     父母係頁面內容節點（Group/Custom/Text/另一個
                          Document）＝contenteditable 編輯島（留言欄／維基
                          編輯格／Notion 呢類 web component）＝輸入位
          ("body",)       父母＝窗口層（Window/Pane）＝根 RootWebArea＝
                          頁面 body（撳 body 收波波嘅舊決定照樣成立）
        UIA 事實：body Document 父母 = Chrome 窗口 Pane（1 級直達）；
        contenteditable 島嘅父母必屬頁面元素。所以第一層父母就分到三面；
        搜尋欄 inner doc 偶見中間隔 Group—island 同樣當輸入位，結果一致。"""
        c = ctrl
        for _ in range(4):
            try:
                c = c.GetParentControl()
            except Exception:
                return ("body", None)
            if c is None:
                return ("body", None)
            try:
                ct = int(c.ControlType)
            except Exception:
                return ("body", None)
            if ct in _EDIT_TYPES and ct != CONTROL_DOCUMENT:
                return ("edit", c)
            if ct == CONTROL_DOCUMENT:      # 嵌套 Document＝島壁
                return ("island", None)
            if ct in (50032, 50033):        # Window / Pane＝窗口層
                return ("body", None)
            return ("island", None)         # 其他頁面容器＝島壁
        return ("body", None)

    def _info_from_doc(self, doc, title: str = ""):
        """Document(0) 控件 → EditInfo／None（統一三面判，三條查詢路徑共用）。"""
        kind, anc = self._doc_kind(doc)
        nh = int(doc.NativeWindowHandle or 0)
        host = self._host_of(doc)
        if kind == "edit" and anc is not None:
            return EditInfo(hwnd=nh, title=title,
                            control_type=int(anc.ControlType), host=host)
        if kind == "island":
            return EditInfo(hwnd=nh, title=title or (doc.Name or ""),
                            control_type=CONTROL_EDIT, host=host)
        return None

    def _hit_edit_ancestor(self, hit):
        """click 命中控件向上 ≤10 級搵編輯祖先；搵到→return 該控件（判決定位
        用），冇→None。Chromium body 都係 Document(50030, hwnd=0)：唔算輸入位
        （要祖先有 edit/combobox—搜尋欄 inner doc 祖先=ComboBox 實測）；
        contenteditable 編輯島（YouTube 留言欄）→ 島本身當輸入位；Word 正文
        Document 有 native hwnd → 當輸入位。ListItem（建議清單）→ None。"""
        c = hit
        for _ in range(10):
            try:
                ct = int(c.ControlType)
                nh = int(c.NativeWindowHandle or 0)
            except Exception:
                return None
            if ct in _EDIT_TYPES and ct != CONTROL_DOCUMENT:
                return c
            if ct == CONTROL_DOCUMENT:
                if nh:
                    return c   # Word 正文呢類 native document
                kind, anc = self._doc_kind(c)
                if kind == "edit" and anc is not None:
                    return anc
                if kind == "island":
                    return c   # contenteditable 留言欄／編輯島
                return None    # 頁面 body：撳 body 照收（用戶舊決定）
            if self._is_web_editable(c):
                return c       # 可 focus 嘅 Text/Custom/Group＝contenteditable 島
            try:
                c = c.GetParentControl()
            except Exception:
                return None
            if c is None:
                return None
        return None

    @staticmethod
    def _host_of(ctrl) -> int:
        """向上一路搵第一個有 NativeWindowHandle 嘅祖先窗口（網頁控件本身 hwnd=0）。"""
        c = ctrl
        for _ in range(16):
            try:
                nh = int(c.NativeWindowHandle or 0)
            except Exception:
                return 0
            if nh:
                return nh
            try:
                c = c.GetParentControl()
            except Exception:
                return 0
            if c is None:
                return 0
        return 0

    # ---- 生命週期 ----
    def start(self) -> None:
        self._stop.clear()
        self._hook_thread = threading.Thread(target=self._hook_loop, daemon=True)
        self._query_thread = threading.Thread(target=self._query_loop, daemon=True)
        self._hook_thread.start()
        self._query_thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._hook_thread is not None:
            tid = getattr(self._hook_thread, "native_id", None)
            if tid:
                user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            self._hook_thread.join(timeout=3)
        if self._query_thread is not None:
            self._query_thread.join(timeout=3)
