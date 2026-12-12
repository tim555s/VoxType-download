# -*- coding: utf-8 -*-
"""GlassTray：自製托盤（Shell_NotifyIconW）＋ GlassMenu 玻璃選單。

換走 pystray：
- 右鍵/左鍵 click 托盤 icon → 玻璃選單喺游標位彈出（唔搶 focus）
- 同 TrayController 相同嘅公開 API（start/stop/update_state/notify/_menu_items），
  main.py 直接換底
- 聆聽中 icon 加綠點（同舊版一樣）
"""
from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Callable, List, Optional

from .glassmenu import GlassMenu

log = logging.getLogger("pcinput")

# ---- 選單 i18n：揀咗辨識語言之後，選單本身都轉用嗰隻語言（用戶要求）----
# 預設（auto／yue）＝繁體中文
_I18N_DEFAULT = {
    "listen": "聆聽", "written": "書面語模式", "strip": "去除標點符號",
    "script": "簡體輸出",
    "caption": "球下面字幕",
    "voiceprint": "聲紋鎖定", "vp_re": "自動重建聲紋",
    "mic": "選擇麥克風", "lang": "選擇語言", "autostart": "開機自動啟動",
    "folder": "打開設定檔資料夾", "orb_reset": "將圓球放回底部中間",
    "quit": "結束 VoxType", "back": "← 返回主菜單", "lang_auto": "自動聽語言",
    "close": "關閉設定頁面",
    "no_mic": "（搵唔到麥克風）", "on": "開", "off": "關",
}
_I18N = {
    "zh": {"listen": "聆听", "written": "书面语模式", "strip": "去除标点符号",
           "script": "简体输出",
           "caption": "球下方字幕",
           "voiceprint": "声纹锁定", "vp_re": "自动重建声纹",
           "mic": "选择麦克风", "lang": "选择语言", "autostart": "开机自动启动",
           "folder": "打开配置文件文件夹", "orb_reset": "将球放回底部中间",
           "quit": "结束 VoxType", "back": "← 返回主菜单", "lang_auto": "自动侦测语言",
           "close": "关闭设置页面",
           "no_mic": "（找不到麦克风）", "on": "开", "off": "关"},
    "en": {"listen": "Listening", "written": "Written mode", "strip": "Remove punctuation",
           "script": "Simplified output",
           "caption": "Orb captions",
           "voiceprint": "Voice lock", "vp_re": "Rebuild voiceprint",
           "mic": "Select microphone", "lang": "Select language", "autostart": "Start on boot",
           "folder": "Open settings folder", "orb_reset": "Reset orb position",
           "quit": "Quit VoxType", "back": "← Back to menu", "lang_auto": "Auto-detect language",
           "close": "Close settings",
           "no_mic": "(no microphone found)", "on": "On", "off": "Off"},
    "ja": {"listen": "音声入力", "written": "文語変換", "strip": "句読点除去",
           "script": "簡体字出力",
           "caption": "オーブ字幕",
           "voiceprint": "声紋ロック", "vp_re": "声紋を再構築",
           "mic": "マイク選択", "lang": "言語選択", "autostart": "自動起動",
           "folder": "設定フォルダを開く", "orb_reset": "オーブ位置を戻す",
           "quit": "VoxType を終了", "back": "← メインメニューへ", "lang_auto": "言語自動判定",
           "close": "設定画面を閉じる",
           "no_mic": "（マイクが見つかりません）", "on": "入", "off": "切"},
    "ko": {"listen": "음성 입력", "written": "문어체 변환", "strip": "구두점 제거",
           "script": "간체 출력",
           "caption": "오브 자막",
           "voiceprint": "성문 잠금", "vp_re": "성문 자동 재구축",
           "mic": "마이크 선택", "lang": "언어 선택", "autostart": "자동 시작",
           "folder": "설정 폴더 열기", "orb_reset": "오브 위치 초기화",
           "quit": "VoxType 종료", "back": "← 메인 메뉴로", "lang_auto": "언어 자동 감지",
           "close": "설정 페이지 닫기",
           "no_mic": "(마이크 없음)", "on": "켬", "off": "껌"},
}

# SenseVoice 模型識嘅語言：auto/yue/zh/en/ja/ko。法/葡/俄/泰列喺度但模型未支援
# （disabled，等换更大模型先啟用）— 用戶要求全部列出。
LANGS = [
    ("auto", None, False),          # label 用 i18n lang_auto
    ("yue", "粵語", False),
    ("zh", "國語（普通話）", False),
    ("en", "English", False),
    ("ja", "日本語", False),
    ("ko", "한국어 (Korean)", False),
    ("fr", "Français（未支援）", True),
    ("pt", "Português（未支援）", True),
    ("ru", "Русский（未支援）", True),
    ("th", "ไทย (Thai)", True),
]

WM_TRAY = 0x0464          # WM_USER+100：托盤回調
NIN_SELECT = 0x0400       # NOTIFYICON_VERSION_4：icon 被 click
NIN_KEYSELECT = 0x0401
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007E
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010

NIM_ADD = 0x0
NIM_MODIFY = 0x1
NIM_DELETE = 0x2
NIM_SETVERSION = 0x4
NIF_MESSAGE = 0x1
NIF_ICON = 0x2
NIF_TIP = 0x4
NIF_STATE = 0x8
NIF_INFO = 0x10
NIF_SHOWTIP = 0x80
NOTIFYICON_VERSION_4 = 0x4
NIIF_INFO = 0x1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x10

shell32 = ctypes.windll.shell32
user32 = ctypes.windll.user32
shell32.Shell_NotifyIconW.restype = wintypes.BOOL
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.c_void_p]
user32.LoadImageW.restype = wintypes.HICON
user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                              ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.DestroyIcon.argtypes = [wintypes.HICON]

_CLASS = "VoxTypeTrayWin"
_TRAY_ACTIVE: dict = {}


class _NID(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.DWORD),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", ctypes.c_uint),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_char * 16),
    ]


def _tray_icon_files() -> tuple[Path, Path]:
    """%APPDATA%\\VoxType 下面預生成兩隻 ico（聆聽/暫停）。"""
    from PIL import Image, ImageDraw

    d = Path(os.environ["APPDATA"]) / "VoxType"
    d.mkdir(parents=True, exist_ok=True)
    listen = d / "tray_listen.ico"
    pause = d / "tray_pause.ico"
    base = Path(__file__).parent / "assets" / "tray.png"
    if not base.exists():
        return pause, pause  # 冇源圖：兩邊都用預設
    try:
        src = Image.open(base).convert("RGBA")
        sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
        src.save(listen, format="ICO", sizes=sizes)
        dot = src.copy()
        dd = ImageDraw.Draw(dot)
        sz = dot.width
        x0 = int(sz * 0.06)
        dd.ellipse((x0, x0, x0 + int(sz * 0.22), x0 + int(sz * 0.22)),
                   fill=(80, 255, 140, 255), outline=(0, 60, 20, 255),
                   width=max(1, sz // 64))
        dot.save(pause, format="ICO", sizes=sizes)
    except Exception:
        log.warning("托盤 icon 預生成失敗", exc_info=True)
    return listen, pause


class GlassTray:
    """同 TrayController 兼容嘅接口。"""

    def __init__(
        self,
        on_toggle_listen: Callable[[], None],
        on_toggle_written: Callable[[], None],
        on_quit: Callable[[], None],
        on_pick_mic: Callable[[str], None],
        mic_names: Optional[List[str]] = None,
        on_toggle_autostart: Optional[Callable[[], None]] = None,
        on_open_folder: Optional[Callable[[], None]] = None,
        on_reset_orb: Optional[Callable[[], None]] = None,
        youtube_url: Optional[str] = None,
        on_toggle_strip: Optional[Callable[[], None]] = None,
        on_pick_lang: Optional[Callable[[str], None]] = None,
        lang: str = "auto",
        on_pick_script: Optional[Callable[[str], None]] = None,
        script: str = "hant",
        on_toggle_voiceprint: Optional[Callable[[bool], None]] = None,
        on_re_enroll: Optional[Callable[[], None]] = None,
        voiceprint: bool = False,
        on_toggle_caption: Optional[Callable[[bool], None]] = None,
        caption: bool = True,
    ):
        self._cb = (on_toggle_listen, on_toggle_written, on_quit, on_pick_mic)
        self._aux = (on_toggle_autostart, on_open_folder, on_reset_orb)
        self._on_strip = on_toggle_strip
        self._on_pick_lang = on_pick_lang
        self.lang = lang
        self._on_pick_script = on_pick_script
        self.script = script  # hant/hans：輸出字形（用戶要求設定欄）
        self._on_vp = on_toggle_voiceprint
        self._on_vp_re = on_re_enroll
        self.voiceprint = voiceprint  # 商用聲紋鎖定開關
        self._on_cap = on_toggle_caption
        self.caption = caption  # 波波下面字幕開關（用戶 12-08 12:1x 要求）
        self._last_tray_t = 0.0  # WM_TRAY 去抖（Win10 雙事件/快速 click）
        self._mic_names = list(mic_names or [])
        self.listening = True
        self.written = False
        self.stripped = False
        self.autostart = False
        self.youtube_url = youtube_url or ""
        self.icon = None  # 兼容舊 test：GlassTray 用自家 hwnd
        self._hwnd = 0
        self._ready = threading.Event()
        self._menu = GlassMenu()
        self._cb_ref = None
        self._hicons: list = []

    # ---- 生命週期 ----
    def start(self) -> None:
        th = threading.Thread(target=self._thread, name="voxtype-tray", daemon=True)
        th.start()
        self._ready.wait(timeout=15)

    def _thread(self) -> None:
        import ctypes as _c

        WNDPROC = _c.WINFUNCTYPE(_c.c_ssize_t, wintypes.HWND, _c.c_uint,
                                 wintypes.WPARAM, wintypes.LPARAM)

        def _wndproc(hwnd, msg, wparam, lparam):
            tray = _TRAY_ACTIVE.get(int(hwnd or 0))
            if tray is not None:
                r = tray._msg(int(hwnd or 0), msg, int(wparam or 0), int(lparam or 0))
                if r is not None:
                    return r
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._cb_ref = WNDPROC(_wndproc)
        inst = ctypes.windll.kernel32.GetModuleHandleW(None)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", _c.c_uint), ("lpfnWndProc", WNDPROC),
                        ("cbClsExtra", _c.c_int), ("cbWndExtra", _c.c_int),
                        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

        wc = WNDCLASSW()
        wc.lpfnWndProc = self._cb_ref
        wc.hInstance = inst
        wc.lpszClassName = _CLASS
        if not user32.RegisterClassW(_c.byref(wc)):
            err = _c.windll.kernel32.GetLastError()
            if err != 1410:
                log.error("托盤 window class 註冊失敗 err=%s", err)
                self._ready.set()
                return
        self._hwnd = user32.CreateWindowExW(
            0, _CLASS, "voxtype-tray", 0, 0, 0, 0, 0,
            None, None, inst, None)
        if not self._hwnd:
            self._ready.set()
            return
        _TRAY_ACTIVE[int(self._hwnd)] = self
        listen_ico, pause_ico = _tray_icon_files()
        for f in (listen_ico, pause_ico):
            hicon = user32.LoadImageW(None, str(f), IMAGE_ICON, 0, 0, LR_LOADFROMFILE)
            if hicon:
                self._hicons.append(hicon)
        nid = _NID()
        nid.cbSize = _c.sizeof(nid)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._hicons[0] if self._hicons else 0
        nid.szTip = "VoxType 語音輸入"
        nid.uVersion = NOTIFYICON_VERSION_4
        if not shell32.Shell_NotifyIconW(NIM_ADD, _c.byref(nid)):
            log.error("托盤 icon 加入失敗")
        nid.uFlags = 0
        shell32.Shell_NotifyIconW(NIM_SETVERSION, _c.byref(nid))
        self.icon = self  # 兼容舊 test 嘅 tray.icon is not None
        # 玻璃選單窗口：同托盤同一條線程（SetCapture 屬線程-affine）
        self._menu._create()
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(_c.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(_c.byref(msg))
            user32.DispatchMessageW(_c.byref(msg))
        _TRAY_ACTIVE.pop(int(self._hwnd or 0), None)
        for h in self._hicons:
            user32.DestroyIcon(h)
        self._hicons.clear()

    def stop(self) -> None:
        if self._hwnd:
            self._menu.shutdown()
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)

    def _msg(self, hwnd: int, msg: int, wp: int, lp: int) -> Optional[int]:
        if msg == WM_TRAY:
            ev_lo = lp & 0xFFFF
            if ev_lo in (NIN_SELECT, NIN_KEYSELECT, WM_LBUTTONUP, WM_RBUTTONUP,
                         WM_CONTEXTMENU):
                # Win10 會將同一個 click 送成兩個事件（或快速 click 連發）
                # → 去抖 250ms；再 click icon = 收埋（toggle），用戶直觀
                now = time.monotonic()
                if now - self._last_tray_t < 0.25:
                    return 0
                self._last_tray_t = now
                if self._menu.is_open():
                    self._menu.close()
                else:
                    self.show_menu()
                return 0
            return 0
        if msg == WM_DESTROY:
            nid = _NID()
            nid.cbSize = ctypes.sizeof(nid)
            nid.hWnd = ctypes.c_void_p(hwnd)
            nid.uID = 1
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            user32.PostQuitMessage(0)
            return 0
        return None

    # ---- 公開狀態 ----
    def update_state(self, listening: Optional[bool] = None,
                     written: Optional[bool] = None,
                     caption: Optional[bool] = None) -> None:
        if listening is not None:
            self.listening = listening
        if written is not None:
            self.written = written
        if caption is not None:
            self.caption = caption
        if self._hwnd and self._hicons:
            nid = _NID()
            nid.cbSize = ctypes.sizeof(nid)
            nid.hWnd = ctypes.c_void_p(self._hwnd)
            nid.uID = 1
            nid.uFlags = NIF_ICON
            nid.hIcon = self._hicons[0] if self.listening else self._hicons[-1]
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def notify(self, title: str, msg: str) -> None:
        if not self._hwnd:
            return
        nid = _NID()
        nid.cbSize = ctypes.sizeof(nid)
        nid.hWnd = ctypes.c_void_p(self._hwnd)
        nid.uID = 1
        nid.uFlags = NIF_INFO | NIF_SHOWTIP
        nid.szInfo = msg[:255]
        nid.szInfoTitle = title[:63]
        nid.dwInfoFlags = NIIF_INFO
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    # ---- 選單 ----
    def _t(self) -> dict:
        return _I18N.get(self.lang, _I18N_DEFAULT)

    def _on_switch_lang(self, code: str) -> None:
        self.lang = code
        if self._on_pick_lang:
            self._on_pick_lang(code)

    def _on_toggle_script(self) -> None:
        self.script = "hant" if self.script == "hans" else "hans"
        if self._on_pick_script:
            self._on_pick_script(self.script)

    def _on_toggle_voiceprint(self) -> None:
        self.voiceprint = not self.voiceprint
        if self._on_vp:
            self._on_vp(self.voiceprint)

    def _on_re_enroll(self) -> None:
        if self._on_vp_re:
            self._on_vp_re()

    def _lang_children(self) -> list:
        t = self._t()
        kids = []
        for code, label, dis in LANGS:
            lab = t["lang_auto"] if code == "auto" else label
            if self.lang == code:
                lab = "√ " + lab  # √（U+221A）雅黑有；✓ 冇會變 □
            if dis:
                kids.append({"label": lab, "disabled": True})
            else:
                # sel＝而家揀咗嘅語言：glassmenu 會用金色字「着重」顯示（用戶要求）
                kids.append({"label": lab, "sel": self.lang == code,
                             "on_click": (lambda c=code: self._on_switch_lang(c))})
        return kids

    def _menu_items(self) -> list:
        t = self._t()
        tl, tw, q, pm = self._cb
        ta, of, ro = self._aux
        items = [
            # 用戶要求：開關做 iOS 式滑動掣（膠囊＋圓點），唔使睇文字都知狀態
            # 用戶 11:53：每行加 MDL2 單色 icon（碼位全部 render 過肉眼確認）
            # 用戶 12-08 12:3x（綠圈截圖）：聆聽行前面個 ✓ 取消—呢行唔再放
            # icon（右邊滑動掣已經表達到狀態，✓ 係多餘）
            {"label": t["listen"], "toggle": self.listening, "on_click": tl},
            {"label": t["written"], "toggle": self.written, "on_click": tw,
             "glyph": "\ue70f"},
        ]
        if self._on_strip is not None:
            items.append({"label": t["strip"], "toggle": self.stripped,
                          "on_click": self._on_strip, "glyph": "\ue8c1"})
        # 用戶要求：設定加多一欄「繁體／簡體輸出」（掣開＝輸出簡體）
        if self._on_pick_script is not None:
            items.append({"label": t["script"], "toggle": self.script == "hans",
                          "on_click": self._on_toggle_script, "glyph": "\ue8d2"})
        # 用戶 12-08 12:1x：『喺設定加多個選項—精靈球下面嘅字幕可以設定開關』
        if self._on_cap is not None:
            items.append({"label": t["caption"], "toggle": self.caption,
                          "on_click": self._on_cap, "glyph": "\ue8c1"})
        # 商用版：聲紋鎖定（淨係認登記咗嘅把聲）＋重新登記
        if self._on_vp is not None:
            items.append({"label": t["voiceprint"], "toggle": self.voiceprint,
                          "on_click": self._on_toggle_voiceprint,
                          "glyph": "\ue72e"})
        if self._on_vp_re is not None:
            # 用戶特別指名呢行要醒目：留聲機 icon（出聲＝登記把聲）
            items.append({"label": t["vp_re"], "on_click": self._on_re_enroll,
                          "glyph": "\ue7e6"})
        kids = [{"label": n, "on_click": (lambda n=n: pm(n))} for n in self._mic_names]
        if not kids:
            kids = [{"label": t["no_mic"], "disabled": True}]
        items.append({"label": t["mic"], "kind": "submenu", "children": kids,
                      "back_label": t["back"], "glyph": "\ue772"})
        if self._on_pick_lang is not None:
            items.append({"label": t["lang"], "kind": "submenu",
                          "children": self._lang_children(),
                          "back_label": t["back"], "glyph": "\uf2b7"})
        if ta is not None:
            items.append({"label": t["autostart"], "toggle": self.autostart,
                          "on_click": ta, "glyph": "\ue945"})
        # 「打開設定檔資料夾」行已撤（用戶 12:07 截圖圈定：呢欄唔需要）
        if ro is not None:
            items.append({"label": t["orb_reset"], "on_click": ro,
                          "glyph": "\ue7c2"})
        items.append({"label": t["close"], "on_click": self._close_menu,
                      "glyph": "\ue711"})
        items.append({"sep": True})
        items.append({"label": t["quit"], "on_click": q, "glyph": "\ue7e8"})
        # 用戶要求：YouTube 頻道改叫「漫遊Tim空」並擺喺最底
        if self.youtube_url:
            items.append({"label": "漫遊Tim空", "icon": "yt",
                          "on_click": self._open_youtube})
        return items

    def _open_youtube(self) -> None:
        import webbrowser

        webbrowser.open(self.youtube_url)

    def _close_menu(self) -> None:
        # 用戶 11:50：右上角 ✕ 成世俾波波壓住—取消 ✕，關閉做返一行
        self._menu.close()

    def show_menu(self) -> None:
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        self._menu.show(pt.x, pt.y, self._menu_items())


def menu_labels(items: list) -> List[str]:
    """測試用：攞選單標籤（連子選單）。"""
    out = []
    for it in items:
        if it.get("sep"):
            continue
        out.append(it["label"])
        for ch in it.get("children", []):
            out.append(ch["label"])
    return out
