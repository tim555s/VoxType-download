"""inject.py 整合測試：真 Word 寫入＋剪貼板還原＋FOCUS_LOST。

用戶明確話唔准再launch Notepad → 目標編輯窗口改用 Word（COM 開新文檔，
讀回 Content.Text 驗證，唔靠 UIA 摷窗口）。
"""
import ctypes
import subprocess
import time

import comtypes.client
import pytest

from pcinput.inject import InjectResult, focused_edit_info, make_injector
from test_focus import _force_foreground  # conftest 已加 tests 入 path

u = ctypes.windll.user32
k = ctypes.windll.kernel32


def _word_running() -> bool:
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq WINWORD.EXE"],
        capture_output=True, text=True).stdout
    return "WINWORD" in out


@pytest.fixture()
def word_doc():
    was_running = _word_running()
    word = comtypes.client.CreateObject("Word.Application")
    word.Visible = True
    doc = word.Documents.Add()
    deadline = time.time() + 12
    hwnd = 0
    while time.time() < deadline:
        hwnd = u.FindWindowW("OpusApp", None)
        if hwnd:
            break
        time.sleep(0.3)
    assert hwnd, "word 未出嚟"
    _force_foreground(hwnd)
    time.sleep(1.0)
    hwnd = u.FindWindowW("OpusApp", None)  # 開新文檔後主窗口 hwnd 可能換過
    # Word 成日將 focus 擺喺標題/共同編輯欄：輪替 SetFocus＋搶 foreground
    # 直到 UIA 話而家真係喺本文（focused_edit_info 有嘢返回）
    info = None
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            word.ActiveWindow.ActivePane.SetFocus()
        except Exception:
            pass
        _force_foreground(hwnd)
        time.sleep(0.5)
        info = focused_edit_info()
        if info is not None and info.hwnd != 0:
            break
    assert info is not None and info.hwnd != 0, "Word 本文 focus 搞唔掂"
    try:
        yield word, hwnd, doc, info
    finally:
        try:
            doc.Close(SaveChanges=0)
        except Exception:
            pass
        if not was_running:
            try:
                word.Quit()
            except Exception:
                pass


def _doc_text(doc):
    deadline = time.time() + 2.0
    text = ""
    while time.time() < deadline:
        text = doc.Content.Text or ""
        if text.strip():
            return text
        time.sleep(0.15)
    return text


def _set_clipboard_text(s):
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x2
    u.OpenClipboard.restype = ctypes.c_bool
    u.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    u.SetClipboardData.restype = ctypes.c_void_p
    k.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    k.GlobalAlloc.restype = ctypes.c_void_p
    k.GlobalLock.argtypes = [ctypes.c_void_p]
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalUnlock.argtypes = [ctypes.c_void_p]
    if not u.OpenClipboard(None):
        raise RuntimeError("OpenClipboard 失敗")
    try:
        u.EmptyClipboard()
        data = s.encode("utf-16-le") + b"\x00\x00"
        h = k.GlobalAlloc(GMEM_MOVEABLE, len(data))
        ctypes.memmove(k.GlobalLock(h), data, len(data))
        k.GlobalUnlock(h)
        if not u.SetClipboardData(CF_UNICODETEXT, h):
            raise RuntimeError("SetClipboardData 失敗")
    finally:
        u.CloseClipboard()


def _get_clipboard_text():
    CF_UNICODETEXT = 13
    u.GetClipboardData.restype = ctypes.c_void_p
    if not u.OpenClipboard(None):
        return None
    try:
        h = u.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        k.GlobalSize.restype = ctypes.c_size_t
        k.GlobalLock.restype = ctypes.c_void_p
        p = k.GlobalLock(ctypes.c_void_p(h))
        n = k.GlobalSize(ctypes.c_void_p(h))
        raw = ctypes.string_at(p, n)
        k.GlobalUnlock(ctypes.c_void_p(h))
        return raw.decode("utf-16-le").rstrip("\x00")
    finally:
        u.CloseClipboard()


def test_inject_ok_and_clipboard_restored(word_doc):
    word, hwnd, doc, info = word_doc
    _set_clipboard_text("SENTINEL")
    injector = make_injector()
    r = injector.inject_text("你好世界 😀", info)
    assert r == InjectResult.OK, r
    assert "你好世界" in _doc_text(doc)
    assert _get_clipboard_text() == "SENTINEL"  # 用戶剪貼板原封還原


def _word_pid(word):
    try:
        return int(word.Hwnd)  # comtypes Word 冇 ProcessId 屬性；用 Hwnd 換算
    except Exception:
        return 0


def test_inject_focus_lost_not_written(word_doc):
    word, hwnd, doc, info = word_doc
    word_hwnd = u.FindWindowW("OpusApp", None) or hwnd
    other = subprocess.Popen(["charmap.exe"])
    try:
        deadline = time.time() + 6
        hm = 0
        while time.time() < deadline:
            fg = u.GetForegroundWindow()
            if fg and fg != word_hwnd:
                hm = fg
                break
            time.sleep(0.2)
        assert hm, "charmap 搶唔到 focus"
        injector = make_injector()
        r = injector.inject_text("唔該寫入我", info)
        assert r == InjectResult.FOCUS_LOST, r
        time.sleep(0.4)
        assert not (doc.Content.Text or "").strip(), "FOCUS_LOST 都寫咗嘢入 word"
    finally:
        other.kill()


def test_keep_edit_focus_same_window_drift():
    """用戶 13:44 Word 實錄：同一文檔 UIA 回報嘅 RICHEDIT50W hwnd 自己郁
    （264174→787992→2164438）→ 注入前覆核要接受「同一 top-level 主人窗內
    edit 子窗 hwnd 漂移」；跨到第二個程式（rootowner 唔同）先至算 focus 走。"""
    from pcinput.focus import EditInfo, CONTROL_EDIT
    from pcinput.inject import keep_edit_focus

    WS_POPUP, WS_CHILD, WS_VISIBLE = 0x80000000, 0x40000000, 0x10000000
    def _mk_edit(parent):
        return u.CreateWindowExW(0, "EDIT", "", WS_CHILD | WS_VISIBLE,
                                 0, 0, 80, 24, parent, 0, 0, None)

    p1 = u.CreateWindowExW(0, "STATIC", "host1", WS_POPUP | WS_VISIBLE,
                           0, 0, 200, 120, 0, 0, 0, None)
    p2 = u.CreateWindowExW(0, "STATIC", "host2", WS_POPUP | WS_VISIBLE,
                           0, 0, 200, 120, 0, 0, 0, None)
    try:
        e1, e2 = _mk_edit(p1), _mk_edit(p1)
        e3 = _mk_edit(p2)
        expected = EditInfo(hwnd=e1, title="", control_type=CONTROL_EDIT)
        # 同一窗內第二個 edit hwnd（= Word 子窗漂移）：唔算 focus 走
        assert keep_edit_focus(
            EditInfo(hwnd=e2, title="", control_type=CONTROL_EDIT), expected)
        # 跨窗（轉咗去第二個程式）：算 focus 走
        assert not keep_edit_focus(
            EditInfo(hwnd=e3, title="", control_type=CONTROL_EDIT), expected)
        # 同一窗但唔係 edit（掣/標籤）：照樣唔肯寫
        assert not keep_edit_focus(
            EditInfo(hwnd=e2, title="", control_type=50026), expected)
        # 完全同一控件：通過
        assert keep_edit_focus(
            EditInfo(hwnd=e1, title="", control_type=CONTROL_EDIT), expected)
    finally:
        for h in (p1, p2):
            u.DestroyWindow(h)

