"""全域熱鍵：RegisterHotKey(hWnd=NULL) → WM_HOTKEY 喺自己線程訊息佇列。"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from typing import Callable, Dict, Optional

user32 = ctypes.windll.user32

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012  # 留意唔係 0x0002（PostThreadMessage 用呢個先收得到）

_VK = {
    "space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x35, "insert": 0x2D, "delete": 0x2E,
}
_MODS = {"alt": MOD_ALT, "ctrl": MOD_CONTROL, "control": MOD_CONTROL,
         "shift": MOD_SHIFT, "win": MOD_WIN}


def parse_combo(s: str) -> tuple[int, int]:
    """「ctrl+shift+space」→ (modifier mask, VK)。"""
    mods = 0
    vk = 0
    for part in s.lower().split("+"):
        part = part.strip()
        if part in _MODS:
            mods |= _MODS[part]
        elif part in _VK:
            vk = _VK[part]
        elif len(part) == 1:
            vk = ord(part.upper())
        else:
            raise ValueError(f"識唔到嘅熱鍵部分: {part!r}")
    if not vk:
        raise ValueError(f"冇主鍵: {s!r}")
    return mods, vk


class GlobalHotkeys:
    def __init__(self, mapping: Dict[str, Callable[[], None]]):
        self._mapping = mapping
        self._by_id: Dict[int, Callable[[], None]] = {}
        self._ids: list[int] = []
        self._thread: Optional[threading.Thread] = None
        self._ok = False

    def _loop(self) -> None:
        from ctypes import wintypes

        next_id = 0xA001
        registered: list[int] = []
        for combo, fn in self._mapping.items():
            try:
                mods, vk = parse_combo(combo)
            except ValueError:
                continue
            if user32.RegisterHotKey(None, next_id, mods, vk):
                registered.append(next_id)
                self._by_id[next_id] = fn
                next_id += 1
            else:
                logging.getLogger("pcinput").warning("熱鍵註冊失敗（已被搶用？）：%s", combo)
        self._ids = registered
        self._ok = bool(registered)

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                fn = self._by_id.get(int(msg.wParam))
                if fn:
                    try:
                        fn()
                    except Exception:
                        pass
        for rid in registered:
            user32.UnregisterHotKey(None, rid)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        deadline = time.time() + 2
        while time.time() < deadline and not self._ok and self._thread.is_alive():
            time.sleep(0.05)

    def registered_ok(self) -> bool:
        return self._ok

    def stop(self) -> None:
        if self._thread is None:
            return
        tid = getattr(self._thread, "native_id", None)
        if tid:
            user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
        self._thread.join(timeout=3)
        self._thread = None
