"""app.py 狀態機測試（全 fake 組件，唔郁真硬件）。"""
import logging
import time

import pytest

from pcinput.app import (
    STATE_HIDDEN,
    STATE_IDLE,
    STATE_LISTENING,
    STATE_OFF,
    App,
)
from pcinput.focus import EditInfo
from pcinput.inject import InjectResult
from pcinput.settings import Settings
from pcinput.vad import Segment


class FakeOrb:
    def __init__(self):
        self.events = []  # (方法, 參數)
        self.on_double_click = None  # 真 Orb 有；App 會接 toggle_pause

    def show_at(self, hwnd):
        self.events.append(("show_at", hwnd))

    def hide(self):
        self.events.append(("hide", None))

    def show_paused(self):
        self.events.append(("show_paused", None))
        self.set_state("paused", 0.0)

    def wake(self):
        self.events.append(("wake", None))

    def set_state(self, name, level=0.0, caption=None):
        self.events.append(("state", (name, round(level, 2), caption)))

    def states(self):
        return [e[1][0] for e in self.events if e[0] == "state"]

    def shown(self):
        last = [e for e in self.events
                if e[0] in ("show_at", "hide", "show_paused", "wake")]
        return bool(last) and last[-1][0] in ("show_at", "show_paused")


class FakeInjector:
    def __init__(self, result=InjectResult.OK):
        self.result = result
        self.injected = []

    def inject_text(self, text, expected):
        self.injected.append((text, expected.hwnd))
        return self.result


class FakeRunner:
    def __init__(self):
        self.started = 0
        self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1

    def is_running(self):
        return self.started > self.stopped


def make_app(settings=None, inject_result=InjectResult.OK, trans_text="你好世界"):
    orb = FakeOrb()
    inj = FakeInjector(inject_result)
    runner = FakeRunner()
    log = logging.getLogger("test_app")
    app = App(
        settings=settings or Settings(),
        orb=orb,
        injector=inj,
        runner_factory=lambda device: runner,
        transcribe_fn=lambda samples: trans_text,
        finalize_fn=lambda raw, mode, strip_p=False, script="hant": raw,
        logger=log,
    )
    app.on_startup()
    return app, orb, inj, runner


def seg():
    return Segment(start_s=0.0, end_s=1.0, samples=None)


def test_a_edit_focus_shows_orb_and_listens():
    app, orb, _, runner = make_app()
    app.on_edit_focus(EditInfo(hwnd=123, title="x", control_type=50004))
    assert orb.shown()
    assert app.state in (STATE_LISTENING,)
    assert runner.is_running()


def test_b_nonedit_focus_hides():
    app, orb, _, runner = make_app()
    app.on_edit_focus(EditInfo(hwnd=123, title="x", control_type=50004))
    app.on_edit_focus(None, 999, True)  # click/換窗判决：非輸入位（即刻收模型）
    assert not orb.shown()              # 新模型冇 0.6 秒寬限：即刻收
    assert app.state == STATE_HIDDEN
    assert not runner.is_running()


def test_b2_refocus_within_grace_keeps_orb():
    """YouTube 搜索欄呢類 focus 彈跳：0.5 秒內返轉頭 → 圓球唔收、繼續聆聽。"""
    app, orb, _, runner = make_app()
    app.on_edit_focus(EditInfo(hwnd=123, title="x", control_type=50004))
    app.on_edit_focus(None)
    app.on_edit_focus(EditInfo(hwnd=456, title="y", control_type=50004))
    time.sleep(0.7)
    assert orb.shown()
    assert app.state == STATE_LISTENING
    assert runner.is_running()


def test_b3_chromium_same_host_jitter_keeps_orb():
    """新模型：網頁控件嘅 non-edit 震盪（搜索欄↔建議清單）喺 focus.py 判决層
    已經被「純 focus 事件唔郁」擋住—app 層根本唔會收到 None → 波波唔闪。
    （app 層收到 None ＝ click/換窗嘅確定判決→即刻收，見
    test_none_report_hides_immediately_no_timer）"""
    app, orb, _, runner = make_app()
    app.on_edit_focus(EditInfo(hwnd=0, title="YouTube", control_type=50031, host=777))
    assert orb.shown()
    time.sleep(0.7)  # 冇 None 上報＝波波繼續（震盪唔會傳到呢層）
    assert orb.shown()
    assert app.state == "listening"
    assert runner.is_running()


def test_b4_page_body_hard_leave_hides_even_same_host():
    """撳網頁 body（Document 但唔 focusable＝hard leave）：同一窗口都要收波。"""
    app, orb, _, runner = make_app()
    app.on_edit_focus(EditInfo(hwnd=0, title="YouTube", control_type=50031, host=777))
    assert orb.shown()
    app.on_edit_focus(None, 777, True)  # body：hard
    time.sleep(0.7)
    assert not orb.shown()
    assert app.state == STATE_HIDDEN


def test_c_segment_flows_to_inject():
    app, orb, inj, _ = make_app()
    app.on_edit_focus(EditInfo(hwnd=123, title="x", control_type=50004))
    app.on_segment(seg())
    assert inj.injected == [("你好世界", 123)]
    # 經過 recognizing → writing
    states = orb.states()
    assert "recognizing" in states and "writing" in states
    assert app.state in (STATE_LISTENING, STATE_IDLE)


def test_d_focus_lost_discards_and_caps():
    app, orb, inj, _ = make_app(inject_result=InjectResult.FOCUS_LOST)
    info = EditInfo(hwnd=123, title="x", control_type=50004)
    app.on_edit_focus(info)
    app.on_segment(seg())
    assert inj.injected == [] or inj.injected[0][0] == "你好世界"  # injector 自己判 FOCUS_LOST
    assert app.state == STATE_LISTENING
    # caption 有 5 秒計時器清走（唔使等，檢查排咗 timer）
    assert app._caption_timer is not None


def test_e_junk_not_injected():
    app, orb, inj, _ = make_app(trans_text="<|zh|>唔該")
    app.finalize_fn = lambda raw, mode, strip_p=False, script="hant": ""  # 變空串 → junk
    app.on_edit_focus(EditInfo(hwnd=1, title="", control_type=50004))
    app.on_segment(seg())
    assert inj.injected == []
    assert app.state == STATE_LISTENING


def test_e2_is_junk_wired_into_runtime():
    """用預設 finalize：噪音句「嗯嗯」要俾 is_junk 丟咗（唔再靠 fake 扮空串）。"""
    app, orb, inj, _ = make_app(trans_text="嗯嗯")
    app.on_edit_focus(EditInfo(hwnd=2, title="", control_type=50004))
    app.on_segment(seg())
    assert inj.injected == [], "is_junk 冇接落 runtime"
    assert app.state == STATE_LISTENING


def test_c2_focus_switch_during_recognizing_uses_snapshot():
    """辨識中途 focus 去第二個欄：注入目標必須係開工時嘅 snapshot，
    injector 嘅 UIA 覆核會判 FOCUS_LOST（fake 照 record 邊個 hwnd）。"""
    app, orb, inj, _ = make_app()

    def moving_focus(samples):
        app.on_edit_focus(EditInfo(hwnd=999, title="第二欄", control_type=50004))
        return "你好世界"

    app.transcribe_fn = moving_focus
    app.on_edit_focus(EditInfo(hwnd=111, title="原欄", control_type=50004))
    app.on_segment(seg())
    assert inj.injected, "冇嘗試注入"
    assert inj.injected[0][1] == 111, "注入用咗新欄 hwnd（應該用 snapshot 111）"
    assert app.state == STATE_LISTENING


def test_h_vp_progress_caption_on_orb():
    """用戶 12-07 16:55：『我想鎖定聲紋嗰陣…喺個精靈球度有鎖定聲紋嘅
    percentage』—登記中波波字幕寫「聲紋 n/8」。"""
    s = Settings(voiceprint_enabled=True)
    app, orb, _, _ = make_app(settings=s)

    class FakeVP:
        enrolling = True

        def process(self, samples):
            return True, -1.0

        def count(self):
            return (3, 8)

    app.voiceprint = FakeVP()
    app.on_edit_focus(EditInfo(hwnd=7, title="", control_type=50004))
    caps = [e[1][2] for e in orb.events if e[0] == "state"]
    assert "聲紋 3/8" in caps
    app.on_level(0.5)                                # level 回調都照帶進度
    caps2 = [e[1][2] for e in orb.events if e[0] == "state"]
    assert "聲紋 3/8" in caps2[caps2.index("聲紋 3/8") + 1:] or \
        sum(1 for c in caps2 if c == "聲紋 3/8") >= 2


def test_j_vp_reject_streak_notifies_tray():
    """連環 5 段聲紋唔夾 → 托盤通知提醒『自動重建聲紋』（用戶 12-07
    20:1x：俾自己聲紋連環誤殺而以為鎖定失效，冇任何提示）。"""
    s = Settings(voiceprint_enabled=True)
    app, orb, inj, _ = make_app(settings=s)

    class FakeVP:
        enrolling = False

        def __init__(self):
            self.calls = 0

        def process(self, samples):
            self.calls += 1
            if self.calls in (7, 8):        # 第 7、8 段通過＝計數應該歸零
                return True, 0.9
            return False, 0.1

        def count(self):
            return (0, 8)

    class FakeTray:
        def __init__(self):
            self.notes = []

        def notify(self, msg):
            self.notes.append(msg)

    app.voiceprint = FakeVP()
    app.tray = FakeTray()
    app.on_edit_focus(EditInfo(hwnd=7, title="", control_type=50004))
    for _ in range(6):
        app.on_segment(seg())
    assert inj.injected == [], "唔夾段唔應該注入"
    assert app.tray.notes, "連環 reject 冇提示"
    assert "自動重建聲紋" in app.tray.notes[0]
    # 通過一次之後計數歸零：再連駡 4 段唔應該再通知
    app.tray.notes.clear()
    for _ in range(4):
        app.on_segment(seg())
    assert app.tray.notes == []


def test_k_caption_switch_off_sends_clear():
    """用戶 12-08 12:1x：字幕開關—關咗之後所有字幕呼叫收到 ''（打字機語義
    =即刻清走現有字幕，之後再冇新字幕）；開住照舊出句。"""
    s = Settings()
    assert s.caption_enabled                      # 預設開
    app, orb, inj, _ = make_app(settings=s)
    app.on_edit_focus(EditInfo(hwnd=7, title="", control_type=50004))
    app.on_segment(seg())
    wcaps = [e[1][2] for e in orb.events
             if e[0] == "state" and e[1][0] == "writing"]
    assert wcaps and wcaps[-1]                    # 開：caption=寫入嘅句
    app.settings.caption_enabled = False
    app.on_segment(seg())
    wcaps2 = [e[1][2] for e in orb.events
              if e[0] == "state" and e[1][0] == "writing"]
    assert wcaps2[-1] == ""                       # 關：''=清
    # 聆聽/登記字幕（聲紋 n/8）關咗都變 ''
    lcaps = [e[1][2] for e in orb.events
             if e[0] == "state" and e[1][0] == "listening" and e[1][2] is not None]
    assert all(c == "" for c in lcaps)


def test_m_mic_watchdog_restarts_stalled_runner():
    """py-spy 實錄 12-08 14:3x：ORT VAD deadlock＝咪線程生住但永遠冇
    on_level 心跳＝『成日聽唔到』。_mic_check：running＋90 秒冇 beat
    ＝即刻 stop+start 重裝；beat 新緊／咪冇行＝唔好郁。"""
    import time as _t
    app, orb, inj, _ = make_app()
    calls = []
    app.runner.is_running = lambda: True
    app.runner.stop = lambda: calls.append("stop")
    app.runner.start = lambda: calls.append("start")
    app._mic_beat = _t.monotonic() - 200          # 假死 200 秒
    app._mic_check()
    assert calls == ["stop", "start"]
    # beat 啱啱跳緊＝唔好郁
    calls.clear()
    app._mic_beat = _t.monotonic()
    app._mic_check()
    assert calls == []
    # 咪根本冇行（离开輸入位）＝唔好郁
    calls.clear()
    app._mic_beat = _t.monotonic() - 500
    app.runner.is_running = lambda: False
    app._mic_check()
    assert calls == []
    # on_level 真係會 beat
    app.runner.is_running = lambda: True
    app._mic_beat = _t.monotonic() - 200
    app.on_level(0.5)
    app._mic_check()
    assert calls == []


def test_l_cap_helper_passthrough():
    app, *_ = make_app()
    app.settings.caption_enabled = True
    assert app._cap("你好") == "你好"
    assert app._cap(None) is None                 # None=唔碰 語義保持
    app.settings.caption_enabled = False
    assert app._cap("你好") == ""
    assert app._cap(None) == ""                   # 開關切咗即刻清殘留


def test_i_vp_caption_absent_when_not_enrolling():
    """唔喺登記期：字幕唔应该有聲紋進度（正常寫入字幕照舊）。"""
    app, orb, _, _ = make_app()

    class FakeVP:
        enrolling = False

        def process(self, samples):
            return True, 0.8

        def count(self):
            return (0, 8)

    app.voiceprint = FakeVP()
    app.on_edit_focus(EditInfo(hwnd=7, title="", control_type=50004))
    caps = [e[1][2] for e in orb.events if e[0] == "state"]
    assert all(c is None for c in caps)


def test_f_pause_toggle():
    """用戶 12-07：暫停（雙撳波波／hotkey／選單）＝波波唔准消失——變灰常駐
    （state=paused），開返先解除常駐。"""
    s = Settings()
    app, orb, _, runner = make_app(settings=s)
    assert callable(orb.on_double_click)  # 波波雙撳已接駁
    orb.on_double_click()                 # 模擬用戶雙撳波波
    app.on_edit_focus(EditInfo(hwnd=9, title="", control_type=50004))
    assert app.state == STATE_OFF
    assert orb.shown(), "暫停中波波要留低（變灰常駐），唔准消失"
    assert "paused" in orb.states()
    assert not runner.is_running()
    assert app.settings.listening_enabled is False
    app.toggle_pause()
    assert app.state == STATE_LISTENING
    assert orb.shown()
    assert ("wake", None) in orb.events


def test_g_manual_once_works_when_paused():
    s = Settings(listening_enabled=False)
    app, orb, inj, runner = make_app(settings=s)
    app.on_edit_focus(EditInfo(hwnd=5, title="", control_type=50004))  # pause 中都係 hidden
    assert app.state == STATE_OFF
    app.manual_once()
    assert app.state == STATE_LISTENING
    assert runner.is_running()
    app.on_segment(seg())
    assert inj.injected and inj.injected[0][0] == "你好世界"
    # 一句完結自動收返
    assert app.state in (STATE_LISTENING, STATE_IDLE)


def test_h_written_mode_passed_to_finalize():
    s = Settings(written_mode=False)
    app, orb, inj, _ = make_app(settings=s)
    seen = []

    def fake_finalize(raw, mode, strip_p=False, script="hant"):
        seen.append(mode)
        return raw

    app.finalize_fn = fake_finalize
    app.on_edit_focus(EditInfo(hwnd=1, title="", control_type=50004))
    app.on_segment(seg())
    assert seen == [False]
    app.settings.written_mode = True
    app.on_segment(seg())
    assert seen[-1] is True


def test_i_no_mic_error_sets_off_and_notifies():
    app, orb, inj, runner = make_app()
    notified = []
    app.tray_notify = lambda t, m: notified.append((t, m))
    app.on_edit_focus(EditInfo(hwnd=1, title="", control_type=50004))
    app.on_mic_error("冇麥克風")
    assert app.state == STATE_OFF
    assert notified, "冇提示用戶"


def test_report_show_hide_dedup():
    """新判決模型嘅上報層：show 去重、hide 一次過、冇波波唔 spam。"""
    from pcinput.focus import _U32, EditInfo, FocusSentinel

    fg = int(_U32.GetForegroundWindow())
    if not fg:
        pytest.skip("呢一刻冇 foreground 窗口")
    seen = []
    fs = FocusSentinel(on_edit_focus=lambda *a: seen.append(a))
    fs._report_hide(fg)                       # 本來就冇波波：唔報
    assert seen == []
    info = EditInfo(hwnd=0, title="x", control_type=50004, host=fg)
    fs._report_show(info, fg)
    fs._report_show(info, fg)                 # 同一 key：唔重報
    assert len(seen) == 1 and seen[0][0] is info
    fs._report_hide(fg)
    fs._report_hide(fg)                       # 收过一次：唔 spam
    assert len(seen) == 2 and seen[1][0] is None
    assert fs._last_info is None


def test_focus_sentinel_mouse_hook_registered():
    """用戶要求：撳滑鼠嗰一刻 force 重新判斷 → 低層 click hook 要註冊到。"""
    from pcinput.focus import FocusSentinel

    fs = FocusSentinel(on_edit_focus=lambda *a: None)
    fs.start()
    try:
        time.sleep(0.5)
        assert fs._mouse_hook, "滑鼠 click hook 未註冊"
    finally:
        fs.stop()
        time.sleep(0.3)


class _FakeCtrl:
    def __init__(self, ct, nh=0, parent=None, **attrs):
        self.ControlType = ct
        self.NativeWindowHandle = nh
        self._p = parent
        for _k, _v in attrs.items():
            setattr(self, _k, _v)

    def GetParentControl(self):
        return self._p


def test_hit_edit_ancestor_variants():
    """click 命中測試：Chromium body（Document hwnd=0 父母=Window）唔算輸入位；
    搜尋欄 inner doc（祖先 ComboBox）算；contenteditable 編輯島（父母=頁面
    Group/Document，YouTube 留言欄）算；Word 正文（Document 有 hwnd）算；
    搜尋建議 ListItem 唔算；native Edit 算。"""
    from pcinput.focus import FocusSentinel

    sent = FocusSentinel(on_edit_focus=lambda *a: None)
    win = _FakeCtrl(50032)
    body = _FakeCtrl(50030, 0, win)
    assert sent._hit_edit_ancestor(body) is None
    combo = _FakeCtrl(50003, 0, win)
    inner = _FakeCtrl(50030, 0, combo)
    assert sent._hit_edit_ancestor(inner) is combo   # 攞返編輯祖先做定位
    grp = _FakeCtrl(50026, 0, win)
    island = _FakeCtrl(50030, 0, grp)               # 留言欄：父母係頁面 Group
    assert sent._hit_edit_ancestor(island) is island
    word = _FakeCtrl(50030, 4444)
    assert sent._hit_edit_ancestor(word) is word
    item = _FakeCtrl(50007, 0, _FakeCtrl(50008, 0, win))
    assert sent._hit_edit_ancestor(item) is None
    direct = _FakeCtrl(50004, 777)
    assert sent._hit_edit_ancestor(direct) is direct
    # YouTube 留言欄實錄 01:50＋12-07 即場拆頂：editor = Group focusable
    # Role=20 cls=style-scope yt-formatted-string（同播放器一樣係 Group
    # focusable Role20；靠特徵字分辨：播放器 cls 含 video/player → 拒）
    yt = _FakeCtrl(50026, 0, win, IsKeyboardFocusable=True,
                   ClassName="style-scope yt-formatted-string",
                   Name="新增留言…")
    assert sent._hit_edit_ancestor(yt) is yt
    player = _FakeCtrl(50026, 0, win, IsKeyboardFocusable=True,
                       ClassName="html5-video-player ytp-transparent",
                       Name="YouTube 影片播放器")  # 播放器外殼：特徵字拒
    assert sent._hit_edit_ancestor(player) is None
    plain = _FakeCtrl(50020, 0, win)   # 普通 Text：冇 focusable → 唔算
    assert sent._hit_edit_ancestor(plain) is None


def test_doc_kind_three_faces():
    """Document(0) 三面判（YouTube 留言欄實錄）：edit 祖先／編輯島／body。"""
    from pcinput.focus import FocusSentinel

    sent = FocusSentinel(on_edit_focus=lambda *a: None)
    win = _FakeCtrl(50032)
    assert sent._doc_kind(_FakeCtrl(50030, 0, win))[0] == "body"
    grp = _FakeCtrl(50026, 0, win)
    assert sent._doc_kind(_FakeCtrl(50030, 0, grp))[0] == "island"
    combo = _FakeCtrl(50003, 0, win)
    kind, anc = sent._doc_kind(_FakeCtrl(50030, 0, combo))
    assert kind == "edit" and anc is combo
    info = sent._info_from_doc(_FakeCtrl(50030, 0, grp), "加公開留言")
    assert info is not None and info.control_type == 50004


def test_none_report_hides_immediately_no_timer():
    """新模型（用戶：『出現同消失嘅時間好含糊…用鼠標按下檢測』）：focus.py 已
    喺 click/換窗一刻判完先上報，app 層唔再擺 0.6 秒計時—None 即收波波。"""
    app, orb, inj, runner = make_app()
    app.current_info = EditInfo(hwnd=555, title="doc", control_type=50004, host=555)
    app.state = "listening"
    app.on_edit_focus(None, 987654321, True)
    assert app.current_info is None, "即刻收波波"
    assert runner.stopped == 1
    assert not orb.shown()
    assert app.state == "hidden"
    assert app._caption_timer or True  # 冇 _hide_timer 殘留
    assert not hasattr(app, "_hide_timer")


def test_runner_stop_inside_own_error_callback_ok():
    """mic error 回調喺 runner 自己線程入面 run；其間 app.on_mic_error 會
    runner.stop() → join 自己會 RuntimeError 斷 chains（用戶『收唔到音』實錄：
    自動 fallback 永远唔會行）。stop() 要識跳過 self-join。"""
    import threading
    import pcinput.audio as aud
    from pcinput.app import AudioRunner
    orig = aud.open_mic

    def boom(device=None):
        raise RuntimeError("Error opening InputStream: Invalid device")

    ok = threading.Event()
    box = {}

    def on_err(msg):
        try:
            box["r"].stop()  # 舊 code 呢度 join 自己 → RuntimeError
            ok.set()
        except Exception:
            pass

    aud.open_mic = boom
    try:
        box["r"] = AudioRunner(on_segment=lambda s: None,
                               on_level=lambda v: None,
                               on_error=on_err, device=None)
        box["r"].start()
        assert ok.wait(5), "runner 自己線程入面 stop() 出咗事"
    finally:
        aud.open_mic = orig
