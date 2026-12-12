# -*- coding: utf-8 -*-
"""玻璃選單：托盤右鍵彈出嘅 ULW 分層選單（同圓球同一種玻璃質感）。

換走 pystray 原生選單：
- 深色玻璃圓角面板＋外圍柔和光暈（同 orb.py 風格一致）
- hover 高亮、展開式麥克風子選單
- 全程唔搶 focus（WS_EX_NOACTIVATE）；點擊面板外自動收埋（SetCapture）
"""
from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes
from typing import Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .orb import (HWND_TOPMOST, SW_HIDE, SW_SHOWNA, SWP_NOACTIVATE, SWP_NOSIZE,
                  ULW_ALPHA, WM_CLOSE, WM_DESTROY, WS_EX_LAYERED,
                  WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_POPUP,
                  gdi32, user32)

log = logging.getLogger("pcinput")

WM_NCHITTEST = 0x0084
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEMOVE = 0x0200
WM_RBUTTONUP = 0x0203
WM_CAPTURECHANGED = 0x0215
WM_SETCURSOR = 0x0020
WM_KEYDOWN = 0x0100
WM_APP_SHOW = 0x8001
WM_APP_CLOSE = 0x8002
WM_MOUSEWHEEL = 0x020A
VK_ESCAPE = 0x1B
HTCLIENT = 1
HTTRANSPARENT = -1
SWP_NOMOVE = 0x0002

_MENU_ACTIVE: dict = {}  # hwnd → GlassMenu
_CLASS = "VoxTypeGlassMenu"

FONT_SOURCES = ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "arial.ttf")


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

# 玻璃面板參數（DIP）
# 注意：ULW 呈現會 R/B 對調（同 orb.py 同一通道慣例）→ 下面數值按「code 值」寫，
# 實際渲染色註喺行尾
PANEL_BG = (32, 20, 16)          # 渲染成深藍 (16,20,32)
PANEL_A = 214
BORDER = (255, 230, 205, 80)     # 渲染成冷白藍邊
ROW_H = 28            # 細行高：用戶話唔想霸佔畫面
PAD = 8
GAP_SEP = 7
FONT_PX_DIP = 14      # 字體（DIP）：16→14 更緊湊
HOVER_FILL = (226, 148, 96, 84)  # 渲染成藍 highlight
TEXT = (250, 242, 236, 255)      # 白
TEXT_DIM = (168, 156, 146, 255)  # 淡灰
RADIUS = 12
MAX_WIDTH_DIP = 440  # 面板闊度上限（DIP）：超長 label（例：麥克風名）改用 … 截斷
MAX_H_FRAC = 0.6     # 面板高度上限 = 工作區高度 × 0.6；超過 → 滾輪 scroll


_fcache: dict = {}


def _font(size: int):
    key = ("base", size)
    if key not in _fcache:
        f = None
        for src in FONT_SOURCES:
            try:
                f = ImageFont.truetype(src, size)
                break
            except OSError:
                continue
        _fcache[key] = f or ImageFont.load_default()
    return _fcache[key]


def _mdl2(size: int):
    """Segoe MDL2 Assets：Windows 原生單色 icon 字體（用戶 11:53:每行加
    icon、風格同玻璃選單/精靈球一致—MDL2 正係玻璃 UI 同款 icon 源）"""
    key = ("mdl2", size)
    if key not in _fcache:
        try:
            _fcache[key] = ImageFont.truetype("segmdl2.ttf", size)
        except OSError:
            _fcache[key] = _font(size)
    return _fcache[key]


# 雅黑冇 Hangul/Thai glyph（會畫 □）→ 呢兩類 label 轉用系統特體
_SCRIPT_SOURCES = {
    "ko": ("malgun.ttf",),                                   # Malgun Gothic
    "th": ("leelawadee-ui-semilight.ttf", "leelawadee-ui.ttf", "tahoma.ttf"),
}


def _font_for(lab: str, size: int):
    try:
        if any('\uac00' <= c <= '\ud7af' for c in lab):
            tag = "ko"
        elif any('\u0e00' <= c <= '\u0e7f' for c in lab):
            tag = "th"
        else:
            return _font(size)
        key = (tag, size)
        if key not in _fcache:
            f = None
            for src in _SCRIPT_SOURCES[tag]:
                try:
                    f = ImageFont.truetype(src, size)
                    break
                except OSError:
                    continue
            _fcache[key] = f or _font(size)
        return _fcache[key]
    except Exception:
        return _font(size)


def _fit_text(d, font, text: str, max_px: int) -> str:
    """超長 label 截到 max_px，末尾加 …。"""
    if max_px <= 0 or d.textlength(text, font=font) <= max_px:
        return text
    lo, hi = 0, len(text) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if d.textlength(text[:mid] + "…", font=font) <= max_px:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo] + "…") if lo > 0 else "…"


def _yt_icon(d: ImageDraw.ImageDraw, x: int, y: int, s: float):
    """細小 YouTube play 按鈕（圓角紅 rectangle＋白三角）。"""
    w, h = int(20 * s), int(14 * s)
    d.rounded_rectangle([x, y, x + w, y + h], radius=int(4 * s), fill=(34, 34, 255, 255))  # 渲染成 YouTube 紅
    cx, cy = x + w // 2, y + h // 2
    tw = int(5 * s)
    d.polygon([(cx - tw // 2 + 1, cy - tw), (cx - tw // 2 + 1, cy + tw), (cx + tw, cy)],
              fill=(255, 255, 255, 255))
    return w


class GlassMenu:
    """一個常駐（show/hide）嘅玻璃選單窗口；show(x,y,items) 喺游標位彈出。

    items: list[dict]，每項：
      {"label": str, "on_click": callable|None, "kind": "item"|"submenu",
       "children": [ {"label","on_click"} ], "disabled": bool,
       "icon": "yt"|None}
    同一段 sep 用 {"sep": True}。
    """

    def __init__(self) -> None:
        self._hwnd = 0
        self._ready = threading.Event()
        self._cb_ref = None
        self._items: list = []
        self._view: Optional[int] = None  # None=主選單；int=第二層（第 i 項 children）
        self._hover = -1
        self._rows: list = []  # [(y0, y1, item, depth)] 面板座標（物理）
        self._phys: Optional[tuple] = None
        self._open = False
        self._captured = False
        self._s = 1.0
        self._pending_xy = (0, 0)
        self._pending_show = False
        self._closing = False
        self._scroll = 0      # 內容滾動（物理 px）
        self._ch = 0          # 內容總高（物理 px）

    # ---- 窗口 ----
    def start(self) -> None:
        th = threading.Thread(target=self._thread, name="voxtype-menu", daemon=True)
        th.start()
        self._ready.wait(timeout=15)

    def _create(self) -> bool:
        """喺目前線程創建選單窗口（SetCapture 係線程-affine，要同 pump 同一條線）。"""
        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, ctypes.c_uint,
                                     wintypes.WPARAM, wintypes.LPARAM)

        def _wndproc(hwnd, msg, wparam, lparam):
            menu = _MENU_ACTIVE.get(int(hwnd or 0))
            if menu is not None:
                r = menu._msg(int(hwnd or 0), msg, int(wparam or 0), int(lparam or 0))
                if r is not None:
                    return r
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._cb_ref = WNDPROC(_wndproc)
        inst = ctypes.windll.kernel32.GetModuleHandleW(None)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", ctypes.c_uint), ("lpfnWndProc", WNDPROC),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

        wc = WNDCLASSW()
        wc.lpfnWndProc = self._cb_ref
        wc.hInstance = inst
        wc.hCursor = user32.LoadCursorW(None, 32512)  # IDC_ARROW（要做真 handle，字面值會 err 87）
        wc.lpszClassName = _CLASS
        if not user32.RegisterClassW(ctypes.byref(wc)):
            err = ctypes.windll.kernel32.GetLastError()
            if err != 1410:  # ERROR_CLASS_ALREADY_USED
                log.error("玻璃選單 window class 註冊失敗 err=%s", err)
                return False
        self._hwnd = user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            _CLASS, "voxtype-glassmenu", WS_POPUP,
            0, 0, 10, 10, None, None, inst, None)
        if not self._hwnd:
            log.error("玻璃選單窗口創建失敗")
            return False
        _MENU_ACTIVE[int(self._hwnd)] = self
        self._ready.set()
        return True

    def _thread(self) -> None:
        if not self._create():
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        _MENU_ACTIVE.pop(int(self._hwnd or 0), None)

    def shutdown(self) -> None:
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)

    # ---- 顯示/隱匿（全部 routing 去 menu 線程：SetCapture 線程-affine）----
    def show(self, x: int, y: int, items: list) -> None:
        """x,y = 物理螢幕座標（游標）。任何線程可 call。"""
        self._items = items
        self._pending_xy = (x, y)
        self._pending_show = True
        user32.PostMessageW(self._hwnd, WM_APP_SHOW, 0, 0)

    def _do_show(self) -> None:
        self._pending_show = False
        x, y = self._pending_xy
        self._view = None
        self._hover = -1
        self._open = True
        self._scroll = 0
        self._layout_and_present(x, y)
        user32.ShowWindow(self._hwnd, SW_SHOWNA)
        user32.SetWindowPos(self._hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        user32.SetCapture(self._hwnd)  # 依家先係同一條線程
        # Win10 shell 嘅托盤 mouse tracking 會喺我哋 SetCapture 之後抢返 capture
        # → 之前 WM_CAPTURECHANGED 即刻 close()，menu 啲出啲收（用戶：「跳、唔穩定」）
        self._captured = user32.GetCapture() == self._hwnd

    def close(self) -> None:
        if self._closing:
            return
        if not self._open and not self._pending_show:
            return
        self._closing = True
        user32.PostMessageW(self._hwnd, WM_APP_CLOSE, 0, 0)

    def _do_close(self) -> None:
        self._closing = False
        if self._open:
            self._open = False
            self._captured = False
            self._hover = -1
            user32.ReleaseCapture()
            user32.ShowWindow(self._hwnd, SW_HIDE)

    def is_open(self) -> bool:
        return self._open

    # ---- 佈局＋繪畫 ----
    def _dpi_at(self, x: int, y: int) -> float:
        try:
            pt = wintypes.POINT(x, y)
            mon = user32.MonitorFromPoint(pt, 2)  # MONITOR_DEFAULTTONEAREST
            shcore = ctypes.windll.shcore
            dpi = ctypes.c_uint(96)
            shcore.GetDpiForMonitor(ctypes.c_void_p(mon), 0, ctypes.byref(dpi), ctypes.byref(dpi))
            return dpi.value / 96.0
        except Exception:
            if self._hwnd:
                d = user32.GetDpiForWindow(self._hwnd)
                if d >= 96:
                    return d / 96.0
            return 1.0

    def _view_items(self) -> list:
        """第二層面板：children 成表＋最頂一個「返回主菜單」（用戶要求：
        咪名太多會攤闊主選單 → 撳「選擇麥克風」先彈第二個表）。"""
        it = self._items[self._view]
        back = {"label": it.get("back_label", "← 返回主菜單"),
                "on_click": self._go_back, "keep_open": True}
        return [back] + list(it.get("children") or [])

    def _go_back(self) -> None:
        self._view = None
        self._hover = -1
        if self._phys:
            self._layout_and_present(self._phys[0], self._phys[1])

    def _build_rows(self) -> tuple[list, int, int]:
        s = self._s
        fh = int(FONT_PX_DIP * s)
        items = self._view_items() if self._view is not None else self._items
        # 計寬（只計而家呢層Visible 行；咪名計落咪表嗰層，主選單唔會俾佢撐闊）
        probe = Image.new("RGBA", (10, 10))
        pd = ImageDraw.Draw(probe)
        width_dip = 200
        for it in items:
            if it.get("sep"):
                continue
            extra = 34 if it.get("icon") == "yt" else 22  # icon 槽 20DIP
            if it.get("toggle") is not None:
                extra += 56  # 右側滑動開關位（用戶要求：開關要直观）
            lab = it["label"]
            if it.get("kind") == "submenu":
                pass  # chevron 改畫右側（用戶 11:53:行首 icon 統一、唔再 › 頭）
            wpx = pd.textlength(lab, font=_font_for(lab, fh))
            width_dip = max(width_dip, int(wpx / s) + PAD * 2 + extra)
        W = int((min(width_dip, MAX_WIDTH_DIP) + 2 * PAD) * s)
        # 計行
        rows = []
        y = int(PAD * s)
        rowh = int(ROW_H * s)
        for i, it in enumerate(items):
            if it.get("sep"):
                y += int(GAP_SEP * s)
                rows.append((y, y, it, i, True, 0))
                y += 1
                continue
            rows.append((y, y + rowh, it, i, False, 0))
            y += rowh
        H = y + int(PAD * s)
        return rows, W, H

    def _layout_and_present(self, x: int, y: int) -> None:
        self._s = self._dpi_at(x, y)
        rows, W, Hc = self._build_rows()
        self._ch = Hc
        # 高度 cap：超過工作區 60% → 窗口收細＋滾輪 scroll（唔該住成個屏）
        pt = wintypes.POINT(x, y)
        mon = user32.MonitorFromPoint(pt, 2)  # MONITOR_DEFAULTTONEAREST
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(mi)
        user32.GetMonitorInfoW(ctypes.c_void_p(mon), ctypes.byref(mi))
        wa = mi.rcWork
        cap = max(int(MAX_H_FRAC * (wa.bottom - wa.top)), 140)
        H = min(Hc, cap)
        if x + W > wa.right - 4:
            x = max(wa.left, wa.right - W - 4)
        if y + H > wa.bottom - 4:
            y = max(wa.top, wa.bottom - H - 4)
        self._scroll = max(0, min(self._scroll, Hc - H))
        user32.SetWindowPos(self._hwnd, HWND_TOPMOST, x, y, W, H, SWP_NOACTIVATE)
        self._rows = rows
        self._phys = (x, y, W, H, self._s)
        self._present()

    def _present(self) -> None:
        if not self._phys:
            return
        x, y, W, H, s = self._phys
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        r = int(RADIUS * s)
        # 外圍光暈（融入桌面，同球球一樣唔会有硬邊）
        halo = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        hd = ImageDraw.Draw(halo)
        hd.rounded_rectangle([2, 2, W - 3, H - 3], radius=r + 2,
                             fill=(210, 160, 120, 46))  # 渲染成冷藍光暈（R/B 對調慣例）
        halo = halo.filter(ImageFilter.GaussianBlur(6 * s))
        img = Image.alpha_composite(img, halo)
        d = ImageDraw.Draw(img)
        # 玻璃面板：base＋頂部微光渐变
        d.rounded_rectangle([2, 2, W - 3, H - 3], radius=r,
                            fill=(*PANEL_BG, PANEL_A), outline=BORDER, width=1)
        gloss = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        gd = ImageDraw.Draw(gloss)
        band = int(H * 0.42)
        for i in range(band):
            a = int(14 * (1 - i / band))
            gd.line([(4, 3 + i), (W - 5, 3 + i)], fill=(255, 255, 255, a))
        mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(mask).rounded_rectangle([2, 2, W - 3, H - 3], radius=r, fill=255)
        gloss.putalpha(Image.composite(gloss.split()[3], Image.new("L", (W, H), 0), mask))
        img = Image.alpha_composite(img, gloss)
        d = ImageDraw.Draw(img)
        fh = int(FONT_PX_DIP * s)
        # 半透明嘢（hover 光塊、分隔線）要放 overlay 再 alpha_composite：
        # ImageDraw 直接 fill 係「覆蓋」唔係「疊加」，alpha 會跌低 → 桌面穿過
        hov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        hd = ImageDraw.Draw(hov)
        sc = self._scroll
        for (y0, y1, it, i, sep, depth) in self._rows:
            if y1 <= sc or y0 >= sc + H:  # 喺視窗外
                continue
            ry0, ry1 = y0 - sc, y1 - sc
            if sep:
                m = int(PAD * s)
                hd.line([(m, ry0), (W - m, ry0)], fill=(255, 220, 200, 40))  # 渲染淡冷線
                continue
            if i == self._hover:
                m = int(6 * s)
                hd.rounded_rectangle([m, ry0 + 2, W - m, ry1 - 2], radius=int(8 * s),
                                     fill=HOVER_FILL)
        if self._ch > H:  # 右側小滾動指示條
            track = H - 8
            th = max(int(track * H / self._ch), int(18 * s))
            span = max(1, self._ch - H)
            ty2 = 4 + int((track - th) * (sc / span))
            hd.rounded_rectangle([W - int(6 * s), ty2, W - int(3 * s), ty2 + th],
                                 radius=int(2 * s), fill=(255, 255, 255, 90))
        img = Image.alpha_composite(img, hov)
        d = ImageDraw.Draw(img)
        for (y0, y1, it, i, sep, depth) in self._rows:
            if sep or y1 <= sc or y0 >= sc + H:
                continue
            ry0 = y0 - sc
            lab = it["label"]
            col = TEXT_DIM if it.get("disabled") else TEXT
            if it.get("sel"):
                # 而家揀咗嘅語言：金色字着重（用戶要求；pre-swap→渲染亮金）
                col = (70, 175, 245, 255)
            tx = int(PAD * s) + (18 if depth else 0) * s
            ty = ry0 + (y1 - y0 - fh) // 2
            if it.get("icon") == "yt":
                _yt_icon(d, tx, ty + (fh - int(14 * s)) // 2, s)
                tx += int(30 * s)
            elif it.get("glyph"):
                # 行首單色 icon（用戶 11:53：觀感靚少少、框唔准增大—槽擺落
                # 左 margin，label 起點淨移 20DIP；icon 粒返大 2px 先認得清）
                gcol = TEXT_DIM if it.get("disabled") else (240, 231, 222, 235)
                d.text((tx, ty - int(2.5 * s)), it["glyph"],
                       font=_mdl2(fh + int(2 * s)), fill=gcol)
                tx += int(20 * s)
            avail = W - tx - int(PAD * s) - 4
            has_tg = it.get("toggle") is not None
            if has_tg:
                avail -= int(50 * s)
            lf = _font_for(lab, fh)  # 韓/泰 label 用特體先至睇得啱
            lab = _fit_text(d, lf, lab, avail)
            d.text((tx, ty), lab, font=lf, fill=col)
            if it.get("kind") == "submenu":
                # 右側 chevron（取代舊「› 喺 label 頭」設計；同 MDL2 風格一致）
                d.text((W - int(PAD * s) - int(14 * s), ty - int(1.5 * s)),
                       "\ue76c", font=_mdl2(fh), fill=TEXT_DIM)
            if has_tg:  # iOS 式滑動開關（用戶要求）：右側膠囊＋圓點
                tg_w = int(38 * s)
                tg_h = int(20 * s)
                tx0 = W - int(PAD * s) - tg_w
                ty0 = ry0 + (y1 - y0 - tg_h) // 2
                on = bool(it["toggle"])
                capsule = (70, 175, 245, 255) if on else (120, 110, 102, 255)
                # ↑ pre-swap：渲染亮金 (245,175,70)（開）／中灰 (102,110,120)（關）
                d.rounded_rectangle([tx0, ty0, tx0 + tg_w, ty0 + tg_h],
                                    radius=tg_h // 2, fill=capsule)
                r = max(2, tg_h // 2 - max(1, int(2 * s)))
                ccx = (tx0 + tg_w - r - max(1, int(2 * s)) if on
                       else tx0 + r + max(1, int(2 * s)))
                ccy = ty0 + tg_h // 2
                d.ellipse([ccx - r, ccy - r, ccx + r, ccy + r],
                          fill=(250, 242, 236, 255))
        # 右上角 ✕ 斜線：已撤（用戶 11:50 指定：波波郁唔郁都壓住嗰位，
        # 關閉功能改做選單最底一行）
        # ULW 呈現
        import os as _os
        if _os.environ.get("VOXTYPE_MENU_SNAP"):  # 測試影相用（唔設 env 零成本）
            try:
                img.save(_os.environ["VOXTYPE_MENU_SNAP"])
            except OSError:
                pass
        self._blit(img, x, y)

    def _blit(self, img: Image.Image, x: int, y: int) -> None:
        from .orb import _BLENDFUNCTION, _BITMAPINFO

        W, H = img.size
        data = img.convert("RGBA").tobytes()  # 同 orb._present 同一通道慣例（實證色準）
        screen = user32.GetDC(None)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(bmi.bmiHeader)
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
            ctypes.memmove(bits, data, W * H * 4)
            pt_dst = wintypes.POINT(x, y)
            pt_src = wintypes.POINT(0, 0)
            size = wintypes.SIZE(W, H)
            blend = _BLENDFUNCTION(0, 0, -1, 1)
            ok = user32.UpdateLayeredWindow(
                self._hwnd, screen, ctypes.byref(pt_dst), ctypes.byref(size),
                mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA)
            if not ok:
                log.warning("選單 UpdateLayeredWindow 失敗 gle=%s",
                            ctypes.windll.kernel32.GetLastError())
            gdi32.SelectObject(mem, old)
            gdi32.DeleteDC(mem)
        finally:
            gdi32.DeleteObject(dib)
            user32.ReleaseDC(None, screen)

    # ---- 消息 ----
    def _msg(self, hwnd: int, msg: int, wp: int, lp: int) -> Optional[int]:
        def _sp():
            px = lp & 0xFFFF
            py = (lp >> 16) & 0xFFFF
            if px >= 0x8000:
                px -= 0x10000
            if py >= 0x8000:
                py -= 0x10000
            return px, py

        if msg == WM_APP_SHOW:
            self._do_show()
            return 0
        if msg == WM_APP_CLOSE:
            self._do_close()
            return 0
        if msg == WM_DESTROY:
            _MENU_ACTIVE.pop(hwnd, None)
            user32.PostQuitMessage(0)
            return 0
        if msg == WM_NCHITTEST:
            return HTCLIENT if self._open else HTTRANSPARENT
        if msg == WM_SETCURSOR:
            return None
        if not self._open:
            return None
        if msg == WM_MOUSEWHEEL:
            # Win10/11 預設「悬停滾動非使用中窗口」→ 滑鼠喺面板上面就收到
            if self._phys and self._ch > self._phys[3]:
                delta = ctypes.c_short((lp >> 16) & 0xFFFF).value
                top = self._ch - self._phys[3]
                self._scroll = max(0, min(top, self._scroll - delta))
                self._present()
            return 0
        if msg in (WM_MOUSEMOVE,):
            if not self._phys:
                return None
            if not self._captured:
                # capture 曾被 shell 搶走：游標返到面板上面就試返攞
                user32.SetCapture(self._hwnd)
                self._captured = user32.GetCapture() == self._hwnd
            cp = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(cp))
            mx, my, W, H, s = self._phys
            px, py = cp.x - mx, cp.y - my  # 游標→面板座標
            cy = py + self._scroll          # →內容座標（scroll 後）
            new = -1
            for (y0, y1, it, i, sep, depth) in self._rows:
                if sep:
                    continue
                if y0 <= cy < y1 and 0 <= px < W:
                    new = i
                    break
            if new != self._hover:
                self._hover = new
                self._present()
            return 0
        if msg in (WM_LBUTTONUP, WM_RBUTTONUP):
            if msg == WM_RBUTTONUP:
                self.close()
                return 0
            if not self._phys:
                self.close()
                return 0
            cp = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(cp))
            mx, my, W, H, s = self._phys
            px, py = cp.x - mx, cp.y - my  # 游標實際位置（capture 下先收到面板外嘅 UP）
            if not (0 <= px < W and 0 <= py < H):
                self.close()
                return 0
            cy = py + self._scroll  # 內容座標
            for (y0, y1, it, i, sep, depth) in self._rows:
                if sep or not (y0 <= cy < y1):
                    continue
                if it.get("disabled"):
                    return 0
                if it.get("kind") == "submenu":
                    # 用戶要求：咪表彈第二個表，主選單唔會俾咪名撐闊
                    self._view = i
                    self._hover = -1
                    self._layout_and_present(self._phys[0], self._phys[1])
                    return 0
                cb = it.get("on_click")
                if not it.get("keep_open"):
                    self.close()
                if cb:
                    try:
                        cb()
                    except Exception:
                        log.warning("選單項目執行失敗", exc_info=True)
                return 0
            return 0
        if msg == WM_LBUTTONDOWN:
            return 0  # capture 開住，等 UP 先決定
        if msg == WM_CAPTURECHANGED:
            # Win10 shell 搶 capture（托盤 click 常見）：**唔好收埋個 menu**。
            # 冇 capture 都照樣收到 panel 內嘅 UP（直接 hit 我哋窗口）；
            # panel 外嘅 click 靠「再 click 托盤 icon（toggle）／ESC／✕」收。
            self._captured = False
            return 0
        if msg == WM_KEYDOWN and wp == VK_ESCAPE:
            self.close()
            return 0
        return None
