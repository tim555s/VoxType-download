"""寫入注入器：確認 focus 仲喺目標 → 剪貼板備份 → Ctrl+V → 還原；
剪貼板路失败先落 VK_PACKET 逐字（照樣繞過 IME）。
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from enum import Enum
from typing import Optional

import uiautomation as auto

from pcinput.focus import EditInfo, is_edit_control, safe_focused

user32 = ctypes.windll.user32
user32.GetForegroundWindow.restype = ctypes.c_uint64  # 64-bit HWND 先至同 UIA host 嘅 int 比較得準
user32.GetAncestor.restype = ctypes.c_uint64
user32.GetAncestor.argtypes = [ctypes.c_uint64, ctypes.c_uint]  # 3=GA_ROOTOWNER
kernel32 = ctypes.windll.kernel32

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
VK_CONTROL = 0x11
VK_V = 0x56
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
INPUT_KEYBOARD = 1

_CLIP_FAIL = object()  # 剪貼板開失敗 sentinel：唔識讀就唔好覆寫用戶嘢


def focused_edit_info() -> Optional[EditInfo]:
    """而家 focus 緊嘅可編輯控件（唔係 edit 就返 None）。"""
    try:
        ctrl = safe_focused(auto)  # YouTube 有陣時俽低 UIA：唔准拖死 runner 線程
        ct = int(ctrl.ControlType)
        hwnd = int(ctrl.NativeWindowHandle or 0)
        name = ctrl.Name or ""
    except Exception:
        return None
    return EditInfo(hwnd=hwnd, title=name, control_type=ct) if is_edit_control(ct) else None


class InjectResult(Enum):
    OK = "ok"
    FOCUS_LOST = "focus_lost"
    FAILED = "failed"


def keep_edit_focus(cur: EditInfo, expected: EditInfo) -> bool:
    """注入前覆核：而家 focus 嘅控件（cur）仲算唔算原本（expected）嗰個輸入位。

    用戶 13:44 Word 實錄：同一份文檔，UIA 每次回報嘅 RICHEDIT50W 子窗 hwnd
    自己都郁（log 一秒內 264174→787992→2164438）→ 嚴格 hwnd 相等會誤判
    「focus 咗走」當面丟字。同一 top-level 主人窗（GA_ROOTOWNER）以內仲係
    edit 控件 → Ctrl+V keyboard 注入照樣送入而家嘅 caret 位 → 唔好丟。
    轉咗去第二個程式（rootowner 唔同）→ 照樣 FOCUS_LOST，唔會寫錯窗。"""
    if cur is None:
        return bool(expected.hwnd == 0 and expected.host)
    if cur.hwnd == expected.hwnd and cur.control_type == expected.control_type:
        return True
    if is_edit_control(cur.control_type) and expected.hwnd and cur.hwnd:
        ra = user32.GetAncestor(ctypes.c_uint64(cur.hwnd), 3)
        rb = user32.GetAncestor(ctypes.c_uint64(expected.hwnd), 3)
        return bool(ra) and ra == rb
    return False


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_ulonglong),  # ULONG_PTR
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_ulonglong),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        # 一定要包齊三個 member，先至攞到真 sizeof(INPUT)＝40（SendInput 檢查）
        _fields_ = [
            ("ki", _KEYBDINPUT),
            ("mi", _MOUSEINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


class _Injector:
    def _send_inputs(self, inputs) -> None:
        arr = (_INPUT * len(inputs))(*inputs)
        n = user32.SendInput(len(inputs), ctypes.byref(arr), ctypes.sizeof(_INPUT))
        if n != len(inputs):
            raise OSError(f"SendInput 得 {n}/{len(inputs)}")

    def _key(self, vk: int = 0, scan: int = 0, flags: int = 0) -> _INPUT:
        inp = _INPUT()
        inp.type = INPUT_KEYBOARD
        inp.ki.wVk = vk
        inp.ki.wScan = scan
        inp.ki.dwFlags = flags
        return inp

    # ---- 剪貼板 ----
    def _save_clipboard_text(self):
        """回傳：str=原有文字；None=剪貼板冇文字格式；_CLIP_FAIL=開到失敗（千祈唔好覆寫）。"""
        user32.GetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalSize.restype = ctypes.c_size_t
        kernel32.GlobalLock.restype = ctypes.c_void_p
        if not user32.OpenClipboard(None):
            return _CLIP_FAIL
        try:
            h = user32.GetClipboardData(CF_UNICODETEXT)
            if not h:
                return None
            p = kernel32.GlobalLock(ctypes.c_void_p(h))
            n = kernel32.GlobalSize(ctypes.c_void_p(h))
            raw = ctypes.string_at(p, n) if p else b""
            kernel32.GlobalUnlock(ctypes.c_void_p(h))
            return raw.decode("utf-16-le").rstrip("\x00")
        finally:
            user32.CloseClipboard()

    def _set_clipboard_text(self, text: Optional[str]) -> bool:
        user32.OpenClipboard.restype = ctypes.c_bool
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        if not user32.OpenClipboard(None):
            return False
        try:
            user32.EmptyClipboard()
            if text is None:
                return True
            data = text.encode("utf-16-le") + b"\x00\x00"
            h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h:
                return False
            ctypes.memmove(kernel32.GlobalLock(h), data, len(data))
            kernel32.GlobalUnlock(h)
            return bool(user32.SetClipboardData(CF_UNICODETEXT, h))
        finally:
            user32.CloseClipboard()

    def _paste(self, text: str) -> bool:
        if not self._set_clipboard_text(text):
            return False
        self._send_inputs([
            self._key(VK_CONTROL),
            self._key(VK_V),
            self._key(VK_V, flags=KEYEVENTF_KEYUP),
            self._key(VK_CONTROL, flags=KEYEVENTF_KEYUP),
        ])
        time.sleep(0.15)
        return True

    def _unicode_type(self, text: str) -> None:
        """VK_PACKET 逐 UTF-16 code unit 送（繞過 IME；慢啲但可靠）。"""
        raw = text.encode("utf-16-le")
        for i in range(0, len(raw), 2):
            unit = int.from_bytes(raw[i: i + 2], "little")
            self._send_inputs([
                self._key(scan=unit, flags=KEYEVENTF_UNICODE),
                self._key(scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
            ])

    def inject_text(self, text: str, expected: EditInfo) -> InjectResult:
        if not text:
            return InjectResult.FAILED

        def _fg_matches_host() -> bool:
            # WhatsApp/WinUI3 等：host 係 WebView 子窗，前景窗係佢嘅 top-level
            # 主人（GetForegroundWindow ≠ host）→ 用 GA_ROOTOWNER 先至啱
            fg = user32.GetForegroundWindow()
            host = expected.host
            return bool(host) and (fg == host
                                   or user32.GetAncestor(ctypes.c_uint64(host),
                                                         3) == fg)

        cur = focused_edit_info()
        if cur is None:
            # 注入期間 focus 震盪／Office UIA 繁忙查唔到 edit（原生窗都會）：
            # 只要前景仍係原本嗰個 top-level 主人窗（host），键盘注入照樣
            # 入到而家嘅 caret → 唔好丟字
            if not _fg_matches_host():
                return InjectResult.FOCUS_LOST
        elif not keep_edit_focus(cur, expected):
            # 網頁輸入位（hwnd=0）：Chromium 會把 focus 報到 inner document 等
            # 不同 type 嘅控件—只要前景仍係同一 host 窗口、或者而家 focus 嘅
            # 都仲係 edit 類，鍵盤注入都入到去 → 當 focus 喺度
            if expected.hwnd == 0 and not (_fg_matches_host()
                                           or is_edit_control(cur.control_type)):
                return InjectResult.FOCUS_LOST
            if expected.hwnd != 0:
                return InjectResult.FOCUS_LOST
        saved = self._save_clipboard_text()
        try:
            pasted = self._paste(text)
        finally:
            if saved is not _CLIP_FAIL:
                self._set_clipboard_text(saved)  # 開失敗過就唔好亂清空用戶剪貼板
        if not pasted:
            self._unicode_type(text)
        return InjectResult.OK


def make_injector() -> _Injector:
    return _Injector()
