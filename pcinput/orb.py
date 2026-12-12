"""透明浮層圓球視窗 v2：純 Win32 Layered Window（UpdateLayeredWindow，per-pixel alpha）。

v1 用 pywebview+WebView2：佢 GPU（DirectComposition）渲染唔食視窗層透明手段
（BackColor/TransparencyKey/colorkey/SetWindowRgn 全部照俾蓋），用戶永遠見到
一塊矩形底。「白色位隱形」呢個要求喺 WebView2 架構下無解 → v2 換標準桌面
overlay 做法：ULW per-pixel alpha，圓以外 alpha=0 = 完全隱形兼唔食鼠標。

關鍵樣式：WS_EX_NOACTIVATE（唔搶 focus）、WS_EX_TOOLWINDOW（唔入 alt-tab）、
WS_EX_TRANSPARENT（點擊穿過）、WS_EX_LAYERED（ULW）、WS_EX_TOPMOST。
"""
from __future__ import annotations

import ctypes
import logging
import math
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from pcinput.focus import monitor_work_rect

WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
# 唔再用 WS_EX_TRANSPARENT：改喺 WM_NCHITTEST 逐點決定——
# 圓盤內 = HTCLIENT（用戶可以拖波）；圓盤外 = HTTRANSPARENT（照舊點擊穿過）
WS_POPUP = 0x80000000
SW_HIDE = 0
SW_SHOWNA = 8
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
HWND_TOPMOST = ctypes.c_void_p(-1)
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_TIMER = 0x0113
WM_NCHITTEST = 0x0084
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEMOVE = 0x0200
HTCLIENT = 1
HTTRANSPARENT = -1
ULW_ALPHA = 0x00000002
TAU = math.tau

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetDpiForWindow.restype = wintypes.UINT
user32.GetDpiForWindow.argtypes = [wintypes.HWND]
user32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.SetTimer.restype = ctypes.c_void_p
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.UINT, wintypes.LPVOID]
user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_void_p]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetDC.restype = wintypes.HDC
user32.GetDC.argtypes = [wintypes.HWND]
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
gdi32.GetPixel.restype = ctypes.c_long
gdi32.GetPixel.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
user32.SetCapture.restype = wintypes.HWND
user32.SetCapture.argtypes = [wintypes.HWND]
user32.ReleaseCapture.restype = wintypes.BOOL
user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.UpdateLayeredWindow.restype = wintypes.BOOL
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC,
    ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
    wintypes.HDC, ctypes.POINTER(wintypes.POINT),
    wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
    ctypes.POINTER(wintypes.LPVOID), wintypes.HANDLE, wintypes.DWORD]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.SelectObject.restype = ctypes.c_void_p
gdi32.SelectObject.argtypes = [wintypes.HDC, ctypes.c_void_p]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
kernel32 = ctypes.windll.kernel32
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]

_CLASS = "pcinput_orb_v2"
_CLASS_DONE = False
_ACTIVE: dict = {}  # hwnd -> OrbUI（WM_TIMER 搵返實例）


def place_rect(
    work: tuple[int, int, int, int], orb_px: int, corner: str
) -> tuple[int, int, int, int]:
    """喺工作區揀個角放圓球；右側角要留 48px 避開 Win+D「顯示桌面」條。"""
    wx, wy, ww, wh = work
    pad = 16
    right_reserve = 48 if corner in ("tr", "br") else 0
    if corner in ("tl", "bl"):
        x = wx + pad
    elif corner in ("tc", "bc"):
        x = wx + (ww - orb_px) // 2  # 用戶裁決：可固定屏幕底部中間
    else:
        x = wx + ww - pad - right_reserve - orb_px
    if corner in ("tl", "tr"):
        y = wy + pad
    else:
        y = wy + wh - pad - orb_px
    return x, y, orb_px, orb_px


# 光暈完整淡出需要嘅窗口邊位（DIP）：rr+3σ(光暈) ≈ 31+12+44 ≈ 88px@1.25 → 36 DIP 夠
ORB_PAD_DIP = 36


# ---- 視覺常數（移植自 orbweb/orb.js，iPhone Siri 色系；用戶要求更飽和 → 加 Sat）----
PALETTE = [
    (46, 204, 190), (86, 156, 255), (171, 71, 255),
    (255, 84, 156), (255, 149, 84), (110, 231, 132),
]


def _saturate(rgb, k=1.18):
    """色彩更突出：向平均色反方向推 k 倍（用戶裁決：中間彩色要突出啲）。"""
    r, g, b = rgb
    m = (r + g + b) / 3.0
    return tuple(int(min(255, max(0, m + (c - m) * k))) for c in (r, g, b))


PALETTE = [_saturate(c) for c in PALETTE]
TARGETS = {
    "idle": {"bright": 0.45, "spin": 0.45, "breathe": 0.030},
    "listening": {"bright": 1.00, "spin": 0.60, "breathe": 0.040},
    "recognizing": {"bright": 1.00, "spin": 1.60, "breathe": 0.030},
    "writing": {"bright": 0.85, "spin": 0.10, "breathe": 0.012},
    # 暫停（用戶 12-07：雙撳波波＝暫時關閉聆聽，波留低變灰）：靜、暗、
    # 唔呼吸—後渲染去彩變灰＋pause 直線（見 _draw_and_present 尾段）
    "paused": {"bright": 0.30, "spin": 0.0, "breathe": 0.0},
}
FRAME_MS = {"idle": 33, "writing": 33, "listening": 16, "recognizing": 16,
            "paused": 33}
# 幻彩字幕打字機（用戶 12-07 17:3x）：打完 hold 0.8 秒再 1.2 秒淡散
CAP_HOLD = 0.8
CAP_FADE = 1.2


def is_double_click(prev: Optional[tuple], now: float, x: int, y: int,
                    dbl_s: float, max_px: float = 14.0) -> bool:
    """手動雙撳偵測（波波窗 class 冇 CS_DBLCLKS，WM_LBUTTONDBLCLK 唔會嚟）：
    prev=(down 時間, x, y)。間隔 <= 系統 double-click 時間 且 位移 <= max_px。
    抽做純函數方便回歸測試。"""
    if prev is None:
        return False
    dt = now - prev[0]
    return 0.0 <= dt <= dbl_s and abs(x - prev[1]) <= max_px \
        and abs(y - prev[2]) <= max_px

WNDPROCTYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_byte), ("BlendFlags", ctypes.c_byte),
                ("SourceConstantAlpha", ctypes.c_byte), ("AlphaFormat", ctypes.c_byte)]


def compute_show_rect(
    work: tuple[int, int, int, int],
    size: int,
    corner: str,
    s: float,
    manual_center: Optional[tuple] = None,
) -> tuple[int, int, int, int]:
    """圓球窗口摆放 (px,py,pw,ph)（物理像素）。
    manual_center（DIP 球心，用戶拖過）優先於 corner；clamp 喺嗰個屏工作區內。
    ORB_PAD_DIP：留畀光暈完整淡出嘅邊位（之前 10 太窄，深色背景見到方形切口）。"""
    pw = int(round((size + 2 * ORB_PAD_DIP) * s))
    ph = int(round((size + 40 + 2 * ORB_PAD_DIP) * s))
    cy_off = int(round((ORB_PAD_DIP + 35) * s))  # 球心喺窗口頂嘅偏移（物理）
    wx, wy, ww, wh = work
    if manual_center:
        cx = int(round(manual_center[0] * s))
        cy = int(round(manual_center[1] * s))
        px = cx - pw // 2
        py = cy - cy_off
        px = max(wx, min(px, wx + ww - pw))
        py = max(wy, min(py, wy + wh - ph))
        return px, py, pw, ph
    x, y, _, _ = place_rect(tuple(int(v / s + 0.5) for v in work), size, corner)
    return int((x - ORB_PAD_DIP) * s), int((y - ORB_PAD_DIP) * s), pw, ph


class OrbUI:
    def __init__(
        self,
        corner: str = "bc",
        size_px: int = 70,
        screenshot_dir: Optional[Path] = None,
    ):
        self._corner = corner
        self._size = size_px
        self._scale = 1.0
        self._screenshot_dir = Path(screenshot_dir) if screenshot_dir else None
        self._ready = threading.Event()
        self._shown = False
        self._in_t = 1.0       # 入場 fade/scale 進度
        self._out_t = 0.0      # 出場動畫進度
        self._out_started = False
        self._closed = False
        self._hwnd = None
        self._timer = 0
        self._timer_ms = 33
        self._lock = threading.Lock()
        self._state = ("idle", 0.0, None)
        self._sm = {"bright": 0.35, "spin": 0.15, "level": 0.0}
        self._t = 0.0
        self._last_tick = time.perf_counter()
        self._pos: Optional[tuple] = None
        self._phys: Optional[tuple] = None
        self._flash = 0.0  # 出現瞬間发光（用戶要求）
        self._bg_bright = False  # 後面係浅色背景？（0.6 秒採樣一次）
        self._bg_next = 0.0
        self._manual_center_dip: Optional[tuple] = None  # 用戶拖過：記低球心（DIP）
        self._drag_off: Optional[tuple] = None
        # 雙撳偵測（用戶 12-07：double-click 波波＝暫停/恢復聆聽）＋暫停常駐
        self.on_double_click = None
        self._last_down: Optional[tuple] = None   # (monotonic, x, y)
        self._down_pos: Optional[tuple] = None    # 拖波 bookkeeping 門檻用
        self._always_on = False                   # 暫停中：hide() 唔收
        # 幻彩字幕打字機（用戶 12-07 17:3x）
        self._cap_text: Optional[str] = None
        self._cap_font = None       # 字幕字體 cache（見 draw step 7）
        self._cap_font_px = -1
        self._cap_t = 0.0      # 已顯示字數（浮點Progress）
        self._cap_age = 0.0    # 打完後過咗幾耐（hold→fade 用）
        self.on_moved: Optional[Callable[[tuple], None]] = None  # main 接去 settings 保存
        self._cb_ref = None  # WNDPROC 一定要 hold 住，唔係 GC 後變殭屍

    # ---- 生命週期 ----
    def start(self) -> None:
        """main thread 呼叫：註冊類別＋起視窗（未 visible）；之後 run_gui() 行 loop。"""
        global _CLASS_DONE
        if not _CLASS_DONE:
            _ACTIVE.clear()

            def _wndproc(hwnd, msg, wparam, lparam):
                hwnd_i = int(hwnd or 0)
                orb = _ACTIVE.get(hwnd_i)
                if orb is not None and msg in (WM_NCHITTEST, WM_LBUTTONDOWN,
                                               WM_LBUTTONUP, WM_MOUSEMOVE):
                    r = orb._msg(hwnd_i, msg, int(wparam or 0), int(lparam or 0))
                    if r is not None:
                        return r
                if msg == WM_TIMER and orb is not None:
                    orb._tick()
                    return 0
                if msg == WM_DESTROY and orb is not None:
                    orb._timer = 0
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._cb_ref = WNDPROCTYPE(_wndproc)

            class _WNDCLASSW(ctypes.Structure):
                _fields_ = [
                    ("style", wintypes.UINT), ("lpfnWndProc", WNDPROCTYPE),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HANDLE),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

            wc = _WNDCLASSW()
            wc.lpfnWndProc = self._cb_ref
            wc.hInstance = kernel32.GetModuleHandleW(None)
            wc.lpszClassName = _CLASS
            if not user32.RegisterClassW(ctypes.byref(wc)):
                raise OSError(f"RegisterClassW 失敗 gle={ctypes.get_last_error()}")
            _CLASS_DONE = True

        self._hwnd = user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            _CLASS, "pcinput-orb", WS_POPUP,
            0, 0, 10, 10, None, None,
            kernel32.GetModuleHandleW(None), None)
        if not self._hwnd:
            raise OSError("起 orb 視窗失敗")
        _ACTIVE[int(self._hwnd)] = self
        self._ready.set()

    def run_gui(self) -> None:
        """main thread 阻塞：Win32 訊息 loop（取代 pywebview loop）。"""
        if self._hwnd and not self._timer:
            self._set_timer(self._timer_ms)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
            if self._closed and not self._shown and msg.message == WM_TIMER:
                pass  # 保持 loop 直到 WM_QUIT（shutdown 會 PostQuitMessage）
        logging.getLogger("pcinput").info("orb GUI loop 完咗")

    def shutdown(self) -> None:
        self._closed = True
        try:
            if self._hwnd:
                user32.ShowWindow(self._hwnd, SW_HIDE)
                user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        except Exception:
            logging.getLogger("pcinput").warning("orb shutdown 失敗（照收工）", exc_info=True)

    def wait_ready(self, timeout: float = 20.0) -> bool:
        return self._ready.wait(timeout)

    def set_manual_center(self, pos_dip: Optional[tuple]) -> None:
        """用戶拖過嘅球心（DIP）；None = 返 corner 預設。"""
        self._manual_center_dip = tuple(pos_dip) if pos_dip else None
        # （選單讓位機制已完全撤走：選單冇 ✕＋最底有關閉行，波波郁到都冇
        #   嘢可遮；用戶 12:12 實錄「跳去中間」後斷線， dead code 一併清走）

    # ---- 顯示 ----
    def show_at(self, focus_hwnd: int) -> None:
        was_full = self._shown and not self._out_started and self._in_t >= 1.0
        hwnd_ref = focus_hwnd or user32.GetDesktopWindow()
        work = monitor_work_rect(hwnd_ref)
        s = 1.0
        if self._hwnd:
            try:
                dpi = user32.GetDpiForWindow(self._hwnd)
                if dpi >= 96:
                    s = dpi / 96.0
            except Exception:
                pass
        px, py, pw, ph = compute_show_rect(
            work, self._size, self._corner, s, self._manual_center_dip)
        logging.getLogger("pcinput").info(
            "orb show：corner=%s work=%s scale=%.2f manual=%s → px(%d,%d)",
            self._corner, work, s, self._manual_center_dip, px, py)
        user32.SetWindowPos(self._hwnd, HWND_TOPMOST, px, py, pw, ph, SWP_NOACTIVATE)
        user32.ShowWindow(self._hwnd, SW_SHOWNA)
        # 唔准 SetForegroundWindow（舊 pywebview 遺產）：ULW+NOACTIVATE 本來唔搶 focus；
        # 之前對 Explorer 改名框／網頁搜索欄返錯 hwnd 會踢走 focus → 改名取消、搜索欄彈跳
        self._pos = (px, py)
        self._phys = (pw, ph, s)
        self._shown = True
        # 首次顯示／收緊一半返嚟 → 播入場；已完全顯示（focus 震盪 re-show）唔重播
        if not was_full:
            self._in_t = 0.0
        self._out_started = False
        self._flash = 1.0  # 每次出現閃一閃光
        self._last_tick = time.perf_counter()
        self._tick()  # 即刻畫第一幀

    def hide(self) -> None:
        """淡出＋縮細動畫（用戶：唔准「忽然唔見」）；完咗先 SW_HIDE。
        暫停中（_always_on）：唔收起—灰波就係「暂停緊」嘅指示（用戶 12-07）。"""
        if self._always_on or not self._shown or self._out_started:
            return
        self._out_started = True
        self._out_t = 0.0

    def show_paused(self) -> None:
        """暫停聆聽：波波留低變灰常駐（用戶 12-07：『double click 佢就會
        暫時關閉聆聽，但個球會留返喺度，只係變咗灰色』）。"""
        self._always_on = True
        self.set_state("paused", 0.0)
        if not self._shown:
            self.show_at(0)   # 唔喺輸入位都照出現（默认 corner／用戶拖過嘅位）

    def wake(self) -> None:
        """恢復聆聽：解除常駐，返返平常「唔喺輸入位就收埋」。"""
        self._always_on = False

    def is_shown(self) -> bool:
        return self._shown

    # ---- 滑鼠：圓盤內可拖波；圓盤外 HTTRANSPARENT 穿過 ----
    def _msg(self, hwnd: int, msg: int, wp: int, lp: int) -> Optional[int]:
        def _sp():  # lparam → 螢幕物理座標
            x = lp & 0xFFFF
            y = (lp >> 16) & 0xFFFF
            if x >= 0x8000:
                x -= 0x10000
            if y >= 0x8000:
                y -= 0x10000
            return x, y

        if msg == WM_NCHITTEST:
            if not self._shown or not self._pos or not self._phys:
                return HTTRANSPARENT
            sx, sy = _sp()
            pt = wintypes.POINT(sx, sy)
            user32.ScreenToClient(hwnd, ctypes.byref(pt))
            W, H, s = self._phys
            dx = pt.x - W / 2.0
            dy = pt.y - (ORB_PAD_DIP + 35.0) * s
            if dx * dx + dy * dy <= (34.0 * s) ** 2:
                return HTCLIENT  # 打中個波：攬住佢可以拖
            return HTTRANSPARENT
        if msg == WM_LBUTTONDOWN:
            if self._shown and self._pos:
                cp = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(cp))
                now = time.monotonic()
                try:
                    dbl_s = max(0.2, user32.GetDoubleClickTime() / 1000.0)
                except Exception:
                    dbl_s = 0.5
                if (self.on_double_click is not None
                        and is_double_click(self._last_down, now, cp.x, cp.y,
                                            dbl_s)):
                    self._last_down = None
                    self._down_pos = None
                    logging.getLogger("pcinput").info("雙撳波波")
                    try:
                        self.on_double_click()
                    except Exception:
                        logging.getLogger("pcinput").warning(
                            "波波雙撳回調失敗", exc_info=True)
                    return 0
                self._last_down = (now, cp.x, cp.y)
                self._down_pos = (cp.x, cp.y)
                self._drag_off = (cp.x - self._pos[0], cp.y - self._pos[1])
                user32.SetCapture(hwnd)
                return 0
            return None
        if msg == WM_MOUSEMOVE:
            if self._drag_off and self._phys:
                cp = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(cp))  # lp 係 client 座標，唔可靠；用真游標
                nx, ny = cp.x - self._drag_off[0], cp.y - self._drag_off[1]
                user32.SetWindowPos(hwnd, HWND_TOPMOST, nx, ny, 0, 0,
                                    SWP_NOSIZE | SWP_NOACTIVATE)
                self._pos = (nx, ny)
                return 0
            return None
        if msg == WM_LBUTTONUP:
            if self._drag_off is not None:
                user32.ReleaseCapture()
                self._drag_off = None
                # 淨係真拖過先 bookkeeping＋save（單撳/雙撳波波唔再當「拖去新
                # 位置」—用戶 12-07 加雙撳暫停，撳吓波波唔應該郁位）
                if self._down_pos is not None:
                    cp = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(cp))
                    moved = (cp.x - self._down_pos[0]) ** 2 \
                        + (cp.y - self._down_pos[1]) ** 2 > (8.0 * (
                            self._phys[2] if self._phys else 1.0)) ** 2
                    self._down_pos = None
                else:
                    moved = False
                if moved and self._pos and self._phys:
                    W, H, s = self._phys
                    cx = (self._pos[0] + W / 2.0) / s
                    cy = (self._pos[1] + (ORB_PAD_DIP + 35.0) * s) / s
                    self._manual_center_dip = (int(round(cx)), int(round(cy)))
                    logging.getLogger("pcinput").info(
                        "用戶拖波去新位置：DIP 球心=%s", self._manual_center_dip)
                    if self.on_moved:
                        try:
                            self.on_moved(self._manual_center_dip)
                        except Exception:
                            logging.getLogger("pcinput").warning(
                                "保存圓球位置失敗", exc_info=True)
                return 0
            return None
        return None

    # ---- 狀態推送 ----
    def set_state(self, name: str, level: float = 0.0, caption: Optional[str] = None) -> None:
        with self._lock:
            # caption=None＝唔碰現有字幕—等打字＋淡散動畫自己完結（舊版
            # _back_to_listening 傳 None 即時抹走寫入句，用戶從來見唔完整）；
            # 新文字先重新打字；""＝即刻清。
            if caption is not None and caption != self._cap_text:
                self._cap_text = caption
                self._cap_t = 0.0
                self._cap_age = 0.0
                logging.getLogger("pcinput").info("字幕打字機啟動：%r", caption[:30])
            self._state = (name, max(0.0, min(1.0, level)), self._cap_text)

    def _tick(self) -> None:
        if not self._shown or self._phys is None or self._pos is None:
            return
        now = time.perf_counter()
        gap = now - self._last_tick
        # 卡波诊断探測（用戶 12-08 13:0x『波波卡住』）：正常幀距 ~0.03s；
        # 出現大坎＝main thread 俾人占用（UIA/GDI/DWM/殺毒 scan）—下次卡
        # 直接喺 log 睇到兇手定係壓根兒冇幀（window 冇咗）
        if gap > 0.6 and time.perf_counter() - getattr(self, "_gap_warn_t", 0.0) > 5.0:
            self._gap_warn_t = now
            logging.getLogger("pcinput").warning(
                "orb 幀距 %.1fs（main thread 俾占用／timer 斷—卡波現場記錄）", gap)
        dt = min(0.05, max(0.005, gap))
        self._last_tick = now
        try:
            self._draw_and_present(dt)
        except Exception:
            logging.getLogger("pcinput").warning("orb 畫幀失敗", exc_info=True)
        with self._lock:
            name = self._state[0]
        ms = FRAME_MS.get(name, 33)
        if ms != self._timer_ms and self._hwnd:
            self._set_timer(ms)

    def _set_timer(self, ms: int) -> None:
        if self._timer:
            user32.KillTimer(self._hwnd, self._timer)
        self._timer = user32.SetTimer(self._hwnd, 0x51, ms, None) or 0
        self._timer_ms = ms

    # ---- 繪畫（移植 orb.js 視覺）----
    def _sample_bg(self) -> bool:
        """球外一圈（8 點、半徑≈1.5 球）桌面亮度中位數 >150 = 浅色背景。
        （中位數抗任務欄/窗口邊單點污染）"""
        try:
            x, y = self._pos
            W, H, s = self._phys
            cx, cy = x + W / 2.0, y + (ORB_PAD_DIP + 35.0) * s
            rad = 48.0 * s
            dc = user32.GetDC(None)
            vals = []
            for i in range(8):
                a = i * math.pi / 4.0
                sx, sy = int(cx + math.cos(a) * rad), int(cy + math.sin(a) * rad)
                v = gdi32.GetPixel(dc, sx, sy)
                if v != -1 and v != 0xFFFFFFFF:
                    vals.append(0.299 * (v & 255) + 0.587 * ((v >> 8) & 255) + 0.114 * ((v >> 16) & 255))
            user32.ReleaseDC(None, dc)
            if not vals:
                return self._bg_bright
            vals.sort()
            mid = len(vals) // 2
            med = vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2.0
            return med > 150
        except Exception:
            return self._bg_bright

    def _draw_and_present(self, dt: float) -> None:
        W, H, s = self._phys
        if time.monotonic() >= self._bg_next:
            self._bg_next = time.monotonic() + 0.6
            self._bg_bright = self._sample_bg()
        bg = self._bg_bright
        with self._lock:
            name, level, caption = self._state
        tg = TARGETS.get(name, TARGETS["idle"])
        k = 1.0 - 0.001 ** dt
        sm = self._sm
        sm["bright"] += (tg["bright"] - sm["bright"]) * k
        sm["spin"] += (tg["spin"] - sm["spin"]) * k
        sm["level"] += ((level if name == "listening" else 0.0) - sm["level"]) * k
        self._t += dt * sm["spin"]
        flash = self._flash
        if flash > 0.0:  # 出現光環 ~0.4 秒消退
            self._flash = flash = max(0.0, flash - dt * 2.6)
        bright = min(1.35, sm["bright"] + 0.65 * flash)  # 發光瞬間成球提亮
        spin, lvl = sm["spin"], sm["level"]

        # 入場/出場缓动（用戶：唔准「突然出/突然冇」）
        if self._in_t < 1.0:
            self._in_t = min(1.0, self._in_t + dt / 0.22)
            env_in = 1.0 - (1.0 - self._in_t) ** 3  # ease-out 升大＋淡入
        else:
            env_in = 1.0
        env = env_in
        shrink = 0.55 + 0.45 * env_in
        if self._out_started:
            self._out_t = min(1.0, self._out_t + dt / 0.35)
            e = 1.0 - self._out_t
            env = pow(e, 1.6)         # ease-in：淡出先慢後快，收結尾唔会突斷
            shrink *= 0.82 + 0.18 * e  # 出場主要以淡出為主，縮細少少就夠
            if self._out_t >= 1.0:
                self._out_started = False
                self._shown = False
                try:
                    user32.ShowWindow(self._hwnd, SW_HIDE)
                except Exception:
                    pass

        breath = 1.0 + math.sin(self._t * 2.1) * tg["breathe"]
        scale = breath * (1.0 + lvl * 0.18) * (0.86 if name == "writing" else 1.0)
        scale *= shrink
        rr = 31.0 * s * scale
        cx, cy = W / 2.0, (ORB_PAD_DIP + 35.0) * s

        # 1) 圓盤 mask（用戶要求：邊緣虛化融入 → 羽化加闊）
        mask = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(mask)
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=255)
        mask = np.asarray(mask.filter(
            ImageFilter.GaussianBlur(max(1.2, 1.8 * s))), np.float32) / 255.0

        # 2) 底盤漸變：深色底 → 深色球；浅色底 → 水藍玻璃底（用戶：白底
        #    黑色底盤好似黑邊，轉水藍色）
        ys, xs = np.mgrid[0:H, 0:W].astype(np.float32)
        dn = np.clip(np.sqrt((xs - cx) ** 2 + (ys - cy) ** 2) / max(rr, 1.0), 0, 1)
        if bg:
            a_in = min(0.30, 0.13 + 0.17 * bright)
            a_out = min(0.52, 0.22 + 0.30 * bright)
            # pre-swap：渲染目標 水藍 頂(63,200,216)→深(22,120,140)
            col = (np.array([216, 200, 63], np.float32) * (1 - dn)[..., None]
                   + np.array([140, 120, 22], np.float32) * dn[..., None])
        else:
            a_in = min(0.34, 0.12 + 0.22 * bright)
            a_out = min(0.55, 0.22 + 0.34 * bright)
            col = (np.array([26, 26, 38], np.float32) * (1 - dn)[..., None]
                   + np.array([6, 6, 12], np.float32) * dn[..., None])
        base = np.zeros((H, W, 4), np.float32)
        base[..., :3] = col / 255.0
        base[..., 3] = a_in * (1 - dn) + a_out * dn
        base[..., :3] *= base[..., 3:]  # premul

        # 3) 6 個 blob（PIL 實心 + 一次 GaussianBlur 模擬 js radial gradient）
        lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dl = ImageDraw.Draw(lay)
        for i, (r, g, b) in enumerate(PALETTE):
            a = self._t + i * TAU / len(PALETTE)
            orbit = rr * (0.50 + 0.10 * math.sin(self._t * 0.9 + i * 1.7) + lvl * 0.14)  # 貼球邊砌彩色邊界（用戶 reference）
            bx = cx + math.cos(a) * orbit
            by = cy + math.sin(a * 1.1 + i) * orbit * 0.82
            br = rr * (0.46 + 0.10 * math.sin(self._t * 1.3 + i * 2.4)) * (1 + lvl * 0.18)
            if bg:
                br *= 1.15  # 水藍底上色塊蓋密啲先見得齊
            al = (0.26 + 0.44 * bright) * (1 + lvl * 0.7)
            if bg:
                al = max(al * 1.15, 0.85)
            al = min(0.98, al)  # 色彩突出（用戶要求）
            rpx = max(1.0, br * 0.66)
            dl.ellipse([bx - rpx, by - rpx, bx + rpx, by + rpx],
                       fill=(r, g, b, int(al * 255)))
        blur_r = 6.5 if name in ("listening", "recognizing") else 4.5
        lay = lay.filter(ImageFilter.GaussianBlur(blur_r * s * 0.9))
        la = np.asarray(lay, np.float32) / 255.0
        la[..., :3] *= la[..., 3:]
        add = np.clip(base + la, 0.0, 1.0)
        add *= mask[..., None]

        # 3.5) 核心 bowtie 星芒（用戶 reference：白色核心＋四瓣彩光＋X 光線）
        pl = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dp = ImageDraw.Draw(pl)
        # 兩條對角 bowtie 光帶（用戶 reference：粉＋青藍交叉）
        for ang, col in ((3 * math.pi / 4 + self._t * 0.25, (180, 110, 255)),
                         (math.pi / 4 + self._t * 0.25, (255, 200, 90))):  # 渲染：粉/青藍
            bx, by = math.cos(ang), math.sin(ang)
            tx, ty = -by, bx
            L, wq = rr * 0.78, rr * 0.20
            dp.polygon([(cx + tx * wq, cy + ty * wq), (cx + bx * L, cy + by * L),
                        (cx - tx * wq, cy - ty * wq), (cx - bx * L, cy - by * L)],
                       fill=(*col, 235))
            for dd in (-0.45 * rr, 0.45 * rr):  # 帶端加色彩 saturation
                qx, qy = cx + bx * dd, cy + by * dd
                qr = rr * 0.16
                dp.ellipse([qx - qr, qy - qr, qx + qr, qy + qr], fill=(*col, 255))
        pl = pl.filter(ImageFilter.GaussianBlur(max(1.0, 0.12 * rr)))
        cl = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dcl = ImageDraw.Draw(cl)
        # 柔和径向光核心（唔係實心白碟）：三層 concentric 漸變
        wr = rr * 0.16 * (1 + lvl * 0.25)
        for f, a in ((1.0, 60), (0.62, 115), (0.34, 190)):
            r_ = wr * f
            dcl.ellipse([cx - r_, cy - r_, cx + r_, cy + r_],
                        fill=(255, 255, 255, min(255, a + int(40 * bright))))
        # 星芒：兩條 bowtie 長三角（用戶 reference 嗰種十字星）
        for ang in (math.pi / 4, 5 * math.pi / 4):
            L, wq = rr * 0.50, rr * 0.085
            bx, by = math.cos(ang), math.sin(ang)
            tx, ty = -by, bx
            p1 = (cx + bx * L, cy + by * L)
            p2 = (cx - bx * L, cy - by * L)
            dcl.polygon([(cx + tx * wq, cy + ty * wq), p1,
                         (cx - tx * wq, cy - ty * wq), p2],
                        fill=(255, 255, 255, min(255, int(150 + 80 * bright))))
        cl = cl.filter(ImageFilter.GaussianBlur(max(1.0, 0.09 * rr)))
        for _l in (pl, cl):
            ca = np.asarray(_l, np.float32) / 255.0
            ca[..., :3] *= ca[..., 3:]
            add = np.clip(add + ca * mask[..., None], 0.0, 1.0)

        # 4) 玻璃層：頂部高光＋圓邊折射光＋玻璃反光點＋出現閃光
        gl = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dg = ImageDraw.Draw(gl)
        grx, gry = cx - 0.35 * rr, cy - 0.5 * rr
        gre = 0.8 * rr
        dg.ellipse([grx - gre * 0.5, gry - gre * 0.5, grx + gre * 0.5, gry + gre * 0.5],
                   fill=(255, 255, 255, int(min(255, 255 * (0.21 if bg else 0.17) * bright))))
        gl = gl.filter(ImageFilter.GaussianBlur(0.35 * rr))

        # （用戶实拍話「有兩條白邊」→ 刪咗內圈折射亮環 rim，淨低外圍光暈）

        spec = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ds = ImageDraw.Draw(spec)
        spr = 0.11 * rr
        spx, spy = cx - 0.38 * rr, cy - 0.56 * rr
        ds.ellipse([spx - spr, spy - spr, spx + spr, spy + spr],
                   fill=(255, 255, 255, int(min(255, 150 + 60 * flash))))
        spec = spec.filter(ImageFilter.GaussianBlur(max(1.0, 1.3 * s)))

        for layer in (gl, spec):
            ga = np.asarray(layer, np.float32) / 255.0
            ga[..., :3] *= ga[..., 3:]
            add = np.clip(add + ga * mask[..., None], 0.0, 1.0)

        # 外圍柔和光暈：圓邊虛化融入桌面（用戶要求）
        avg = tuple(int(sum(c[i] for c in PALETTE) / len(PALETTE)) for i in range(3))
        halo = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dh = ImageDraw.Draw(halo)
        halo_a = int(6 + 8 * bright) if bg else int(34 * (0.6 + 0.4 * bright))
        dh.ellipse([cx - rr - 4 * s, cy - rr - 4 * s, cx + rr + 4 * s, cy + rr + 4 * s],
                   fill=(*avg, halo_a))
        halo = halo.filter(ImageFilter.GaussianBlur(0.38 * rr))
        ha = np.asarray(halo, np.float32) / 255.0
        ha[..., :3] *= ha[..., 3:]
        add = np.clip(add + ha, 0.0, 1.0)

        if flash > 0.02:  # 出現嗰下：外擴光環＋成球光暈
            fl = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            df = ImageDraw.Draw(fl)
            fr = rr * (1.0 + 0.22 * (1.0 - flash))
            fw = max(2, int(round(7.0 * flash * s)))
            df.ellipse([cx - fr, cy - fr, cx + fr, cy + fr],
                       outline=(170, 215, 255, int(215 * flash)), width=fw)
            df.ellipse([cx - rr, cy - rr, cx + rr, cy + rr],
                       fill=(200, 230, 255, int(46 * flash)))
            fl = fl.filter(ImageFilter.GaussianBlur(4.0 * s))
            fa = np.asarray(fl, np.float32) / 255.0
            fa[..., :3] *= fa[..., 3:]
            add = np.clip(add + fa, 0.0, 1.0)  # 光環可以出圈（玻璃球外面嘅光）

        # 5) demul → uint8
        alpha = add[..., 3:] * env  # 入/出場淡入淡出
        rgb = np.where(alpha > 0.004, add[..., :3] / np.maximum(alpha, 1e-4), 0.0)
        out = np.dstack([np.clip(rgb * 255, 0, 255).astype(np.uint8),
                         np.clip(alpha * 255, 0, 255).astype(np.uint8)])
        img = Image.fromarray(out, "RGBA")

        # 5.5) 暫停：成球去彩變暖灰＋中央 pause 兩條直線（用戶 12-07：
        #      雙撳暫停＝波波留低變灰，一眼知緊咩狀態）
        if name == "paused":
            arr = np.asarray(img, np.float32)
            lum = (0.2126 * arr[..., 0] + 0.7152 * arr[..., 1]
                   + 0.0722 * arr[..., 2])
            warm = np.stack([lum, lum * 0.985, lum * 0.96], axis=-1)
            arr = np.dstack([np.clip(warm, 0, 255).astype(np.uint8),
                             arr[..., 3].astype(np.uint8)])
            img = Image.fromarray(arr, "RGBA")
            ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            do = ImageDraw.Draw(ov)
            bw, gap = max(2, int(3.4 * s)), max(3, int(5.0 * s))
            hgt = rr * 0.52
            for sgn in (-1, 1):
                x0 = cx + sgn * (gap / 2 + bw / 2) - bw / 2
                do.rounded_rectangle([x0, cy - hgt / 2, x0 + bw, cy + hgt / 2],
                                     radius=max(1, int(1.6 * s)),
                                     fill=(52, 50, 48, 215))
            img = Image.alpha_composite(img, ov)

        # 6) recognizing 旋轉弧
        if spin > 0.8:
            ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            do = ImageDraw.Draw(ov)
            rad = rr - 5 * s
            wid = max(1, int(round(1.5 * s)))
            for j in range(3):
                a0 = self._t * 3 + j * TAU / 3
                do.arc([cx - rad, cy - rad, cx + rad, cy + rad],
                       math.degrees(a0), math.degrees(a0 + 0.7),
                       fill=(255, 255, 255, 140), width=wid)
            img = Image.alpha_composite(img, ov)

        # 7) 字幕條：幻彩 RGB 逐字打字機＋打完慢慢淡散
        #    （用戶 12-07 17:3x：『波波下面啲字變成幻彩嘅 RGB，逐字出然
        #    跟住慢慢消失；輸入框嘅字都係逐個字出現』—字幕節奏貼近注入
        #    逐字打字嘅感覺）
        if caption:
            n = len(caption)
            if self._cap_t < n:
                # 打字速度：全句 ~1.2 秒打完（短句起碼 8 字/秒）
                self._cap_t = min(n, self._cap_t + dt * max(8.0, n / 1.2))
            else:
                self._cap_age += dt
            show = caption[: int(self._cap_t)]
            if self._cap_age >= CAP_HOLD + CAP_FADE:
                show = ""
            fade = 1.0
            if self._cap_age > CAP_HOLD:
                fade = max(0.0, 1.0 - (self._cap_age - CAP_HOLD) / CAP_FADE)
            if show:
                # 字體 cache（用戶 12-08 12:3x『精簡程式令執行加快』）：字體
                # load 每次 ~ms，打字期間 30fps 每次 load 係白燒；size 不變就
                # 重用。Bold face（用戶 12-07 23:3x 要真粗體）fallback 雅黑→默認
                fpx = max(11, int(13 * s))
                if self._cap_font is None or self._cap_font_px != fpx:
                    try:
                        self._cap_font = ImageFont.truetype(
                            r"C:\Windows\Fonts\msyhbd.ttc", fpx)
                    except OSError:
                        try:
                            self._cap_font = ImageFont.truetype(
                                r"C:\Windows\Fonts\msjh.ttc", fpx)
                        except OSError:
                            self._cap_font = ImageFont.load_default()
                    self._cap_font_px = fpx
                font = self._cap_font
                # 全句寬度用嚟置中＋過長截斷
                _probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
                bbox = _probe.textbbox((0, 0), show, font=font)
                tw = bbox[2] - bbox[0]
                if tw > W - 2 * int(4 * s):
                    cut = max(4, len(show) * (W - 2 * int(4 * s)) // max(tw, 1))
                    show = show[:cut]
                    bbox = _probe.textbbox((0, 0), show, font=font)
                    tw = bbox[2] - bbox[0]
                tx = (W - tw) // 2 - bbox[0]
                # 貼住波波底（用戶 12-07 18:0x：『升返高啲近返精靈球』）
                ty = int((ORB_PAD_DIP + 35 + 31 + 7) * s)
                # 陰影層（黑，跟 fade）
                sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                ImageDraw.Draw(sh).text((tx + int(1 * s), ty + int(1 * s)), show,
                                        font=font, fill=(0, 0, 0, int(180 * fade)))
                img = Image.alpha_composite(img, sh)
                # 用戶 12-07 19:4x：『改為白色字，字嘅邊緣改為 RGB』—
                # 主體純白，字外一圈彩虹描邊，光帶按時間 Flowing（阔譜平滑）
                xs = np.arange(W, dtype=np.float32)
                hue = (xs / (2.2 * max(W, 1)) - self._t * 0.55) % 1.0
                h6 = hue * 6.0
                k = np.floor(h6).astype(np.int32) % 6
                f = h6 - np.floor(h6)
                P, Q, T = 0.10, 1.0 - 0.9 * f, 0.10 + 0.9 * f  # hsv(s=.9,v=1)
                r_ = np.select([k == 0, k == 1, k == 2, k == 3, k == 4, k == 5],
                               [1.0, Q, P, P, T, 1.0])
                g_ = np.select([k == 0, k == 1, k == 2, k == 3, k == 4, k == 5],
                               [T, 1.0, 1.0, Q, P, P])
                b_ = np.select([k == 0, k == 1, k == 2, k == 3, k == 4, k == 5],
                               [P, P, T, 1.0, 1.0, Q])
                strip = np.stack([r_, g_, b_], axis=-1)          # (W,3)
                # 1) 彩虹邊：同句 8 向 offset 白字 → 逐像素鋪 flowing strip，
                #    掕住嘅一圈就被彩虹光帶掃過
                st = max(2, int(round(1.8 * s)))
                edge = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                de = ImageDraw.Draw(edge)
                for ddx in (-st, 0, st):
                    for ddy in (-st, 0, st):
                        if ddx or ddy:
                            de.text((tx + ddx, ty + ddy), show, font=font,
                                    fill=(255, 255, 255, 255))
                # 朦朦朧朧嘅 RGB（用戶 12-07 19:4x：『我好喜歡嗰種朦朦朧朧
                # 嘅 RGB』）—描邊層 blur 成柔和光暈再上色
                edge = edge.filter(ImageFilter.GaussianBlur(st * 1.15 * s))
                ea = np.asarray(edge)[..., 3].astype(np.float32) / 255.0 * fade
                layc = np.zeros((H, W, 4), np.float32)
                layc[..., 3] = ea
                layc[..., :3] = strip[None, :, :] * ea[..., None]  # premul
                img = Image.alpha_composite(
                    img, Image.fromarray((np.clip(layc, 0, 1) * 255).astype(np.uint8),
                                         "RGBA"))
                # 2) 白色主體蓋上—玻璃質感（用戶 12-07 19:5x：『希望字體同
                #    精靈球嗰個透明效果一樣』）：字頂明亮、字底漸透明，背景
                #    透出嚟＝同波波玻璃球一樣嘅半透质感（ULW alpha 直接混入桌面）
                body = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                ImageDraw.Draw(body).text((tx, ty), show, font=font,
                                          fill=(255, 255, 255, 255))
                ba = np.asarray(body)[..., 3].astype(np.float32) / 255.0 * fade
                glyph_h = max(1.0, 18.0 * s)
                ys_ = np.arange(H, dtype=np.float32)
                # 頂 1.0 → 底 0.62 垂直漸變（用戶投訴『唔清楚』：底部透明度
                # 由 0.45 提升；保留玻璃感但字體更加實）字以外無所謂 alpha=0
                gl_ = 0.62 + 0.38 * np.clip(1.0 - (ys_ - ty) / glyph_h, 0.0, 1.0)
                layb = np.zeros((H, W, 4), np.float32)
                layb[..., 3] = ba
                layb[..., :3] = ba[..., None] * gl_[:, None, None]  # 白 premul×漸變
                img = Image.alpha_composite(
                    img, Image.fromarray((np.clip(layb, 0, 1) * 255).astype(np.uint8),
                                         "RGBA"))

        self._present(img.tobytes(), W, H)

    def _present(self, rgba_bytes: bytes, W: int, H: int) -> None:
        x, y = self._pos
        screen = user32.GetDC(None)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = W
        bmi.bmiHeader.biHeight = -H  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        bits = wintypes.LPVOID()
        dib = gdi32.CreateDIBSection(screen, ctypes.byref(bmi), 0,
                                     ctypes.byref(bits), None, 0)
        try:
            mem = gdi32.CreateCompatibleDC(screen)
            old = gdi32.SelectObject(mem, dib)
            ctypes.memmove(bits, rgba_bytes, W * H * 4)
            pt_dst = wintypes.POINT(x, y)
            pt_src = wintypes.POINT(0, 0)
            size = wintypes.SIZE(W, H)
            blend = _BLENDFUNCTION(0, 0, -1, 1)  # AC_SRC_OVER, 0, 255, AC_SRC_ALPHA
            ok = user32.UpdateLayeredWindow(
                self._hwnd, screen, ctypes.byref(pt_dst), ctypes.byref(size),
                mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA)
            if not ok:
                # throttle：DWM 塞車時 30fps 全部失敗＝唔好每秒刷 30 行
                if time.perf_counter() - getattr(self, "_ulw_warn_t", 0.0) > 5.0:
                    self._ulw_warn_t = time.perf_counter()
                    logging.getLogger("pcinput").warning(
                        "UpdateLayeredWindow 失敗 gle=%s",
                        ctypes.windll.kernel32.GetLastError())
            gdi32.SelectObject(mem, old)
            gdi32.DeleteDC(mem)
        finally:
            gdi32.DeleteObject(dib)
            user32.ReleaseDC(None, screen)

    # ---- 验收截圖（best-effort：桌面 region grab）----
    def capture_screenshots(self, states=("idle", "listening", "recognizing")) -> list[Path]:
        if not self._screenshot_dir or not self._shown or not self._pos:
            return []
        from PIL import ImageGrab

        out: list[Path] = []
        self._screenshot_dir.mkdir(parents=True, exist_ok=True)
        rc = wintypes.RECT()
        user32.GetWindowRect(self._hwnd, ctypes.byref(rc))
        for st in states:
            self.set_state(st, 0.5 if st == "listening" else 0.0)
            time.sleep(0.25)
            img = ImageGrab.grab(bbox=(rc.left, rc.top, rc.right, rc.bottom),
                                 all_screens=True)
            p = self._screenshot_dir / f"orb_{st}.png"
            img.save(p)
            out.append(p)
        return out
