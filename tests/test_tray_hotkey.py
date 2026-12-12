"""hotkey.py / tray.py 測試：combo 解析、真 RegisterHotKey＋SendInput、autostart 註冊表、tray 選單。"""
import ctypes
import time

from pcinput.hotkey import GlobalHotkeys, parse_combo


def test_parse_combo():
    MOD_ALT, MOD_CONTROL, MOD_SHIFT = 1, 2, 4
    assert parse_combo("ctrl+shift+space") == (MOD_CONTROL | MOD_SHIFT, 0x20)
    assert parse_combo("alt+shift+space") == (MOD_ALT | MOD_SHIFT, 0x20)
    assert parse_combo("alt+shift+z") == (MOD_ALT | MOD_SHIFT, ord("Z"))


def _send_combo(vk_mods, vk):
    """SendInput 送出熱鍵（KEYUP 帶標記）。"""
    u = ctypes.windll.user32

    class KB(ctypes.Structure):
        _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_uint), ("time", ctypes.c_uint),
                    ("dwExtraInfo", ctypes.c_ulonglong)]

    class MI(ctypes.Structure):
        _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                    ("mouseData", ctypes.c_uint), ("dwFlags", ctypes.c_uint),
                    ("time", ctypes.c_uint), ("dwExtraInfo", ctypes.c_ulonglong)]

    class IN(ctypes.Structure):
        class U(ctypes.Union):
            _fields_ = [("ki", KB), ("mi", MI), ("hi", KB)]
        _anonymous_ = ("u",)
        _fields_ = [("type", ctypes.c_uint), ("u", U)]

    def key(v, flags=0):
        i = IN(); i.type = 1; i.ki.wVk = v; i.ki.dwFlags = flags
        return i

    mods = []
    if vk_mods & 1:
        mods.append(0x12)
    if vk_mods & 2:
        mods.append(0x11)
    if vk_mods & 4:
        mods.append(0x10)
    inputs = [key(m) for m in mods] + [key(vk), key(vk, 2)] + [key(m, 2) for m in reversed(mods)]
    arr = (IN * len(inputs))(*inputs)
    assert u.SendInput(len(inputs), ctypes.byref(arr), ctypes.sizeof(IN)) == len(inputs)


def test_global_hotkey_fires():
    fired = []
    hk = GlobalHotkeys({"alt+shift+z": lambda: fired.append(1)})
    hk.start()
    assert hk.registered_ok(), "RegisterHotKey 失敗（可能搶咗左組合）"
    try:
        time.sleep(0.3)
        _send_combo(*parse_combo("alt+shift+z"))
        deadline = time.time() + 3
        while time.time() < deadline and not fired:
            time.sleep(0.1)
        assert fired, "熱鍵冇触发回調"
    finally:
        t0 = time.time()
        hk.stop()
        # WM_QUIT 要真係令 GetMessageW 返回（之前常數錯食 3 秒先停到）
        assert time.time() - t0 < 1.5, "hotkey 線程停唔到（WM_QUIT 常數？）"
        assert hk._thread is None


def test_autostart_registry_roundtrip():
    from pcinput.tray import set_autostart

    name = "pcinput-test"
    try:
        set_autostart(True, value_name=name)
        assert _read_run_value(name) is not None
        set_autostart(False, value_name=name)
        assert _read_run_value(name) is None
    finally:
        _delete_run_value(name)


def _read_run_value(name):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def _delete_run_value(name):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, name)
    except OSError:
        pass


def test_tray_menu_caption_toggle():
    """用戶 12-08 12:1x：『喺設定加多個選項—精靈球下面嘅字幕可以設定開關』"""
    from pcinput.trayglass import GlassTray, menu_labels

    hits = []
    tray = GlassTray(on_toggle_listen=lambda: None,
                     on_toggle_written=lambda: None,
                     on_quit=lambda: None,
                     on_pick_mic=lambda n: None,
                     mic_names=[],
                     on_open_folder=lambda: None,
                     on_reset_orb=lambda: None,
                     on_toggle_caption=lambda: hits.append(1),
                     caption=False)
    joined = "|".join(menu_labels(tray._menu_items()))
    assert "球下面字幕" in joined
    it = next(x for x in tray._menu_items() if x.get("label") == "球下面字幕")
    assert it["toggle"] is False                  # 跟 caption=False 表態
    it["on_click"]()
    assert hits                                   # click 會 flip settings
    tray2 = GlassTray(on_toggle_listen=lambda: None,
                      on_toggle_written=lambda: None, on_quit=lambda: None,
                      on_pick_mic=lambda n: None, mic_names=[],
                      on_open_folder=lambda: None, on_reset_orb=lambda: None)
    # 冇接 callback（舊 test/舊組裝）＝呢行唔會無端端出現
    assert "球下面字幕" not in menu_labels(tray2._menu_items())


def test_tray_menu_labels():
    from pcinput.trayglass import GlassTray, menu_labels

    tray = GlassTray(on_toggle_listen=lambda: None,
                     on_toggle_written=lambda: None,
                     on_quit=lambda: None,
                     on_pick_mic=lambda n: None,
                     mic_names=["麥克風 (Realtek)"],
                     on_open_folder=lambda: None,
                     on_reset_orb=lambda: None,
                     on_toggle_strip=lambda: None,
                     on_pick_lang=lambda c: None,
                     on_pick_script=lambda s: None,
                     on_toggle_voiceprint=lambda b: None,
                     on_re_enroll=lambda: None,
                     youtube_url="https://www.youtube.com/@852timHKS")
    joined = "|".join(menu_labels(tray._menu_items()))
    assert any(it.get("label") == "聆聽" and it.get("toggle") is True
               for it in tray._menu_items())   # 第一欄＝滑動開關（開）
    assert "結束 VoxType" in joined
    assert "書面語模式" in joined
    assert "去除標點符號" in joined
    assert "簡體輸出" in joined          # 用戶要求：輸出字形欄
    assert "聲紋鎖定" in joined           # 商用版：speaker voice-lock
    assert "自動重建聲紋" in joined
    assert "選擇麥克風" in joined
    assert "麥克風 (Realtek)" in joined
    assert "選擇語言" in joined          # 語言第二層面板
    assert "自動聽語言" in joined
    assert "√ 自動聽語言" in joined     # 當前語言有 √
    assert "粵語" in joined
    assert "將圓球放回底部中間" in joined
    assert "漫遊Tim空" in joined         # YouTube 頻道改名
    # 最尾一項必須係漫遊Tim空（用戶要求擺最底）
    items = [it for it in tray._menu_items() if not it.get("sep")]
    assert items[-1]["label"] == "漫遊Tim空"
    # 揀咗嘅語言要标 sel（glassmenu 用金色字着重·用戶要求）
    tray.lang = "yue"
    lang_it = next(it for it in tray._menu_items()
                   if it.get("label") == "選擇語言")
    kids = lang_it["children"]
    assert next(k for k in kids if k["label"] == "√ 粵語")["sel"] is True
    assert not next(k for k in kids if k["label"] == "English").get("sel")


def test_tray_script_toggle():
    """「簡體輸出」掣：click → hant↔hans，callback 收到新值，toggle 反映。"""
    from pcinput.trayglass import GlassTray

    seen = []
    tray = GlassTray(on_toggle_listen=lambda: None,
                     on_toggle_written=lambda: None,
                     on_quit=lambda: None,
                     on_pick_mic=lambda n: None,
                     on_pick_script=seen.append,
                     script="hant")
    row = next(it for it in tray._menu_items() if it.get("label") == "簡體輸出")
    assert row["toggle"] is False
    row["on_click"]()
    assert seen == ["hans"] and tray.script == "hans"
    row = next(it for it in tray._menu_items() if it.get("label") == "簡體輸出")
    assert row["toggle"] is True
    row["on_click"]()
    assert seen == ["hans", "hant"] and tray.script == "hant"


def test_tray_voiceprint_toggle():
    """「聲紋鎖定」掣＋「自動重建聲紋」行：toggle callback 收 bool；
    重新登記 call callback。"""
    from pcinput.trayglass import GlassTray

    seen = []
    renel = []
    tray = GlassTray(on_toggle_listen=lambda: None,
                     on_toggle_written=lambda: None,
                     on_quit=lambda: None,
                     on_pick_mic=lambda n: None,
                     on_toggle_voiceprint=seen.append,
                     on_re_enroll=lambda: renel.append(1),
                     voiceprint=False)
    row = next(it for it in tray._menu_items() if it.get("label") == "聲紋鎖定")
    assert row["toggle"] is False
    row["on_click"]()
    assert seen == [True] and tray.voiceprint is True
    re_row = next(it for it in tray._menu_items() if it.get("label") == "自動重建聲紋")
    re_row["on_click"]()
    assert len(renel) == 1  # 自動重建 callback 叫咗一次


def test_tray_menu_i18n_follows_lang():
    """揀咗語言 → 選單標籤轉用嗰隻語言（用戶要求）。"""
    from pcinput.trayglass import GlassTray, menu_labels

    tray = GlassTray(on_toggle_listen=lambda: None,
                     on_toggle_written=lambda: None,
                     on_quit=lambda: None,
                     on_pick_mic=lambda n: None,
                     mic_names=["Mic (Realtek)"],
                     on_pick_lang=lambda c: None,
                     on_pick_script=lambda s: None,
                     on_toggle_voiceprint=lambda b: None,
                     on_re_enroll=lambda: None,
                     lang="en")
    joined = "|".join(menu_labels(tray._menu_items()))
    assert "Listening" in joined
    assert "Simplified output" in joined
    assert "Voice lock" in joined       # 聲紋鎖定 i18n
    assert "Rebuild voiceprint" in joined
    assert "Select microphone" in joined
    assert "Quit VoxType" in joined
    tray.lang = "ja"
    joined = "|".join(menu_labels(tray._menu_items()))
    assert "音声入力" in joined
    assert "VoxType を終了" in joined


def test_tray_icon_starts_and_stops():
    from pcinput.trayglass import GlassTray

    tray = GlassTray(on_toggle_listen=lambda: None,
                     on_toggle_written=lambda: None,
                     on_quit=lambda: None,
                     on_pick_mic=lambda n: None)
    tray.start()
    try:
        time.sleep(0.8)
        assert tray._hwnd and tray._menu._hwnd, "托盤/選單窗口未起"
    finally:
        tray.stop()
        time.sleep(0.5)


def test_tray_menu_click_toggle_and_debounce():
    """Win10 穩定性：icon click 開 menu；250ms 內重複事件去抖（唔會 re-show
    「跳」）；隔陣再 click = toggle 收埋。"""
    import ctypes

    from pcinput.trayglass import GlassTray, WM_RBUTTONUP, WM_TRAY

    u = ctypes.windll.user32
    tray = GlassTray(on_toggle_listen=lambda: None,
                     on_toggle_written=lambda: None,
                     on_quit=lambda: None,
                     on_pick_mic=lambda n: None)
    tray.start()
    try:
        time.sleep(0.8)
        lp = WM_RBUTTONUP
        u.PostMessageW(tray._hwnd, WM_TRAY, 1, lp)
        deadline = time.time() + 2
        while time.time() < deadline and not tray._menu.is_open():
            time.sleep(0.05)
        assert tray._menu.is_open(), "第一個 click 應該開 menu"
        # 短時間內連發兩個（Win10 重複事件）→ 去抖，唔 should 收/重開
        u.PostMessageW(tray._hwnd, WM_TRAY, 1, WM_RBUTTONUP)
        u.PostMessageW(tray._hwnd, WM_TRAY, 1, WM_RBUTTONUP)
        time.sleep(0.15)
        assert tray._menu.is_open(), "去抖 window 內唔應該收/跳"
        # 隔 0.3s 再 click → toggle 收埋
        time.sleep(0.3)
        u.PostMessageW(tray._hwnd, WM_TRAY, 1, WM_RBUTTONUP)
        deadline = time.time() + 2
        while time.time() < deadline and tray._menu.is_open():
            time.sleep(0.05)
        assert not tray._menu.is_open(), "再 click 應該 toggle 收埋"
    finally:
        tray.stop()
        time.sleep(0.5)


def test_glassmenu_capture_stolen_does_not_close():
    """Win10 shell 搶 capture（WM_CAPTURECHANGED）→ 選單唔應該即時收埋。"""
    import ctypes

    from pcinput.glassmenu import GlassMenu, WM_CAPTURECHANGED

    u = ctypes.windll.user32
    m = GlassMenu()
    m.start()
    try:
        m.show(200, 200, [{"label": "試下", "on_click": lambda: None}])
        time.sleep(0.3)
        assert m.is_open()
        u.PostMessageW(m._hwnd, WM_CAPTURECHANGED, 0, 0)
        time.sleep(0.3)
        assert m.is_open(), "capture 被搶唔好收 menu（Win10 實測會抽風）"
    finally:
        m.shutdown()
        time.sleep(0.3)


def test_glassmenu_click_action():
    """玻璃選單：彈出→游標移入第一項 click→執行回調＋收埋；再彈出→面板外 click→收埋。"""
    import ctypes

    from pcinput.glassmenu import GlassMenu

    u = ctypes.windll.user32
    m = GlassMenu()
    m.start()
    try:
        fired = []
        m.show(200, 200, [{"label": "試下", "on_click": lambda: fired.append(1)},
                          {"label": "第二", "on_click": lambda: fired.append(2)}])
        time.sleep(0.3)
        assert m.is_open()
        r = ctypes.wintypes.RECT()
        u.GetWindowRect(m._hwnd, ctypes.byref(r))
        ry0, ry1 = m._rows[0][0], m._rows[0][1]  # 第一行實際 y（頂空帶會郁）
        u.SetCursorPos(r.left + 50, r.top + (ry0 + ry1) // 2)  # 第一行範圍內
        u.PostMessageW(m._hwnd, 0x0202, 0, 0)
        deadline = time.time() + 2
        while time.time() < deadline and not fired:
            time.sleep(0.05)
        assert fired == [1], fired
        assert not m.is_open()
        m.show(200, 200, [{"label": "試下", "on_click": lambda: fired.append(3)}])
        time.sleep(0.3)
        assert m.is_open()
        u.SetCursorPos(r.right + 400, r.top + 20)  # 面板外（capture 全局收到）→ 淨係收埋
        u.PostMessageW(m._hwnd, 0x0202, 0, 0)
        deadline = time.time() + 2
        while time.time() < deadline and m.is_open():
            time.sleep(0.05)
        assert not m.is_open()
        assert fired == [1], fired
    finally:
        m.shutdown()
        time.sleep(0.3)
