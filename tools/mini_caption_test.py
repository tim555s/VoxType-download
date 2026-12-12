"""mini 重現幻彩字幕（有訊息 loop）—驗證 orb 打字機渲染。"""
import ctypes
import ctypes.wintypes as wt
import threading
import time
from ctypes import byref, c_void_p

from PIL import Image

u = ctypes.windll.user32
g = ctypes.windll.gdi32
u.GetWindowDC.restype = c_void_p
u.GetWindowDC.argtypes = [c_void_p]
u.ReleaseDC.argtypes = [c_void_p, c_void_p]
u.PrintWindow.argtypes = [c_void_p, c_void_p, ctypes.c_uint]
g.CreateCompatibleDC.restype = c_void_p
g.CreateCompatibleDC.argtypes = [c_void_p]
g.SelectObject.restype = c_void_p
g.SelectObject.argtypes = [c_void_p, c_void_p]
g.CreateDIBSection.restype = c_void_p
g.CreateDIBSection.argtypes = [c_void_p, ctypes.c_void_p, ctypes.c_uint,
                               ctypes.POINTER(c_void_p), c_void_p, ctypes.c_uint]
g.DeleteDC.argtypes = [c_void_p]
g.DeleteObject.argtypes = [c_void_p]

from pcinput.orb import OrbUI

o = OrbUI(corner="bc", size_px=70)
o.start()


class BIH(ctypes.Structure):
    _fields_ = [("s", wt.DWORD), ("w", ctypes.c_long), ("h", ctypes.c_long),
                ("p", wt.WORD), ("c", wt.WORD), ("m", wt.DWORD), ("sz", wt.DWORD),
                ("x", ctypes.c_long), ("y", ctypes.c_long), ("cl", wt.WORD),
                ("ch", wt.WORD), ("u", wt.DWORD), ("sz2", wt.DWORD),
                ("xo", ctypes.c_long), ("yo", ctypes.c_long), ("cn", wt.DWORD),
                ("ch2", wt.DWORD)]


def shot(name):
    r = wt.RECT()
    u.GetWindowRect(o._hwnd, byref(r))
    Wd, Ht = r.right - r.left, r.bottom - r.top
    bi = BIH()
    bi.s = ctypes.sizeof(BIH)
    bi.w = Wd
    bi.h = -Ht
    bi.p = 1
    bi.c = 32
    bi.m = 0
    ppv = c_void_p()
    hdc = u.GetWindowDC(o._hwnd)
    hb = g.CreateDIBSection(hdc, byref(bi), 0, byref(ppv), None, 0)
    mdc = g.CreateCompatibleDC(hdc)
    g.SelectObject(mdc, hb)
    u.PrintWindow(o._hwnd, mdc, 2)
    buf = ctypes.string_at(ppv.value, Wd * Ht * 4) if ppv.value else b""
    g.DeleteDC(mdc)
    g.DeleteObject(hb)
    u.ReleaseDC(o._hwnd, hdc)
    Image.frombuffer("RGB", (Wd, Ht), buf, "raw", "BGRX", 0, 1).save(
        f"F:/pcinput/{name}.png")
    print("SHOT", name, "cap_t", round(o._cap_t, 1), "age", round(o._cap_age, 2),
          "timer", o._timer, flush=True)


def worker():
    time.sleep(1.0)
    o.show_at(u.GetDesktopWindow())
    time.sleep(0.6)
    o.set_state("writing", 1.0, "你好世界幻彩測試逐字出")
    for i in range(6):
        time.sleep(0.35)
        shot(f"mm_{i}")
    time.sleep(1.6)
    shot("mm_done")
    u.PostMessageW(o._hwnd, 0x0010, 0, 0)


threading.Thread(target=worker, daemon=True).start()
o.run_gui()
print("loop exit, cap_t final:", round(o._cap_t, 1))
