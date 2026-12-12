"""聲紋鎖定（speaker.py）測試：真 model＋真 wav fixtures。"""
import wave

import numpy as np
import pytest

from pcinput.speaker import (
    ENROLL_TARGET,
    THRESHOLD,
    VoicePrint,
    VP_MODEL_PATH,
)

pytestmark = pytest.mark.skipif(
    not VP_MODEL_PATH.exists(), reason="声纹模型未落机（跑 tools/fetch_models.py）")


def read16k(name: str) -> np.ndarray:
    from pcinput.vad import MODELS_DIR

    with wave.open(str(MODELS_DIR / "test_wavs" / name), "rb") as w:
        sr = w.getframerate()
        n = w.getnframes()
        d = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
    if sr != 16000:
        idx = np.arange(int(n * 16000 / sr)) * sr / 16000
        d = np.interp(idx, np.arange(n), d).astype(np.float32)
    return d


def segs(x: np.ndarray, n: int):
    """平均分 n 段（每段 ≥0.6s 先會入登記）。"""
    parts = np.array_split(x[: n * 15000 - 8000], n)
    return [p.astype(np.float32) for p in parts if len(p) >= int(0.6 * 16000)]


def test_short_phrases_now_gated(tmp_path, monkeypatch):
    """用戶 12-08 15:4x：之前 <0.6 秒段完全繞過鎖＝其他人短語直接入字。
    而家 0.35 秒起都 gate（短段用寬松 SHORT_THR），<0.35 秒先放行。"""
    from pcinput.speaker import SHORT_THR, THRESHOLD
    vp = VoicePrint(tmp_path)
    base = np.zeros(192, np.float32); base[0] = 1.0
    q = [base.copy() for _ in range(ENROLL_TARGET)]
    monkeypatch.setattr(vp, "_embed", lambda s: q.pop(0))
    vp.start_enroll()
    for _ in range(ENROLL_TARGET):
        vp.process(np.zeros(12000, np.float32))
    assert not vp.enrolling

    def emb_with(cos: float) -> np.ndarray:
        t = np.zeros(192, np.float32); t[1] = 1.0
        e = cos * base + (1 - cos ** 2) ** 0.5 * t
        return e / np.linalg.norm(e)

    # 0.45s 短段 cos=0.25 < SHORT_THR → 拒（舊版完全繞過＝照入字）
    monkeypatch.setattr(vp, "_embed", lambda s: emb_with(0.25))
    ok, sc = vp.process(np.zeros(int(0.45 * 16000), np.float32))
    assert not ok and abs(sc - 0.25) < 1e-3
    # 0.45s 短段 cos=0.33 ∈ [SHORT_THR, THRESHOLD) → 寬松放行（防反鎖家用家
    # 自己嘅語氣詞「嗯」「喂」），但唔准 drift（短段 emb 唔準）
    monkeypatch.setattr(vp, "_embed", lambda s: emb_with(0.33))
    before = vp._protos.copy()
    ok2, sc2 = vp.process(np.zeros(int(0.45 * 16000), np.float32))
    assert ok2 and sc2 < THRESHOLD
    assert np.allclose(vp._protos, before)      # 短段通過都唔污染檔
    # <0.35s：連 embedding 都算唔准 → 放行 (-1)
    ok3, sc3 = vp.process(np.zeros(int(0.30 * 16000), np.float32))
    assert ok3 and sc3 == -1.0


def test_rejected_segments_never_pollute(tmp_path, monkeypatch):
    """用戶 12-08 15:2x『重建咗聲紋都照認到其他人嘅聲』根因測試：舊設計連
    被拒段（cos>=ADAPT_FLOOR=0.26）都照 EMA 拉檔＝電視旁白被拒 3 次＝被吸
    3 次＝cos 爬過 THRESHOLD 變合法洩入。而家淨係通過段先 drift，被拒段
    永遠留在檔外—rej 幾多次個檔都一動不動。"""
    from pcinput.speaker import THRESHOLD
    vp = VoicePrint(tmp_path)
    base = np.zeros(192, np.float32); base[0] = 1.0
    tilt = np.zeros(192, np.float32); tilt[1] = 1.0
    q = [base.copy() for _ in range(ENROLL_TARGET)]
    monkeypatch.setattr(vp, "_embed", lambda s: q.pop(0))
    vp.start_enroll()
    for _ in range(ENROLL_TARGET):
        vp.process(np.zeros(12000, np.float32))
    assert not vp.enrolling and vp.has_profile()
    before = vp._protos.copy()
    tv = 0.30 * base + (1 - 0.30 ** 2) ** 0.5 * tilt
    tv /= np.linalg.norm(tv)
    assert float(tv @ base) < THRESHOLD              # 電視段 cos=0.30＝ rej
    monkeypatch.setattr(vp, "_embed", lambda s: tv.copy())
    oks = [vp.process(np.zeros(12000, np.float32))[0] for _ in range(12)]
    assert not any(oks)                              # 12 次全部照拒（舊設計
    assert np.allclose(vp._protos, before)           # 中段會自癒放行＝洩入）


def test_multi_prototype_blocks_tv_voice(tmp_path, monkeypatch):
    """用戶 12-08 10:2x『鎖唔定聲音』根因測試：登記 8 段有兩種聲線（a⊥b，
    如平時同激氣聲），電視旁白 c 對兩者 cos 都得 0.3—單一平均 profile 對 c
    嘅 cos=0.424 過 0.38 門檻＝電視入咗字（舊設計必錯）；多原型 max-cos=0.3
    ＜門檻＝正確拒。"""
    from pcinput.speaker import THRESHOLD
    vp = VoicePrint(tmp_path)
    a = np.zeros(192, np.float32); a[0] = 1.0
    b = np.zeros(192, np.float32); b[1] = 1.0
    c = np.zeros(192, np.float32)
    c[0] = c[1] = 0.3
    c[2] = (1 - 0.18) ** 0.5
    assert abs(float(c @ a) - 0.3) < 1e-5 and abs(float(c @ b) - 0.3) < 1e-5
    # 單平均 profile（舊設計）對 c 會過閘＝證明需要多原型
    mean_p = (a + b) / np.sqrt(2.0)
    assert float(mean_p @ c) >= THRESHOLD
    q = [a.copy() for _ in range(4)] + [b.copy() for _ in range(4)] + [c.copy()]
    monkeypatch.setattr(vp, "_embed", lambda s: q.pop(0))
    vp.start_enroll()
    for _ in range(ENROLL_TARGET):
        vp.process(np.zeros(12000, np.float32))
    assert vp._protos is not None and len(vp._protos) == 8
    ok_tv, sc_tv = vp.process(np.zeros(12000, np.float32))   # 呢段 embed=c
    assert not ok_tv and abs(sc_tv - 0.3) < 1e-4, "電視把聲應該被多原型 gate 拒"
    q.append(b.copy())                 # 下一段 embed=b：第二種聲線嘅真人新段
    ok_own, sc_own = vp.process(np.zeros(12000, np.float32))
    assert ok_own and sc_own > 0.9, "兩種聲線都要認（nearest 原型）"
    """用戶 12-07 16:55：波波要有「鎖定聲紋 percentage」—count() 俾字幕用。"""
    vp = VoicePrint(tmp_path)
    assert vp.count() == (0, ENROLL_TARGET)          # 未登記
    vp.start_enroll()
    assert vp.count() == (0, ENROLL_TARGET)
    vp.process(read16k("yue.wav")[:16000])
    assert vp.count() == (1, ENROLL_TARGET)
    vp.cancel_enroll()
    assert vp.count() == (0, ENROLL_TARGET)


def test_enroll_auto_drops_foreign_segments(tmp_path, monkeypatch):
    """用戶 12-07 16:55『揀個表鎖定邊一段聲紋』自動版：主人段互相一致性高、
    外人段低 → 自我對照剔走。（短段真 model cos 好低（0.05-0.3），用固定
    向量 decouple embedding 質量，淨測剔走算法。）"""
    vp = VoicePrint(tmp_path)
    base = np.zeros(192, np.float32); base[0] = 1.0
    tilt = np.zeros(192, np.float32); tilt[1] = 1.0
    main = [ (0.9 * base + 0.1 * tilt) / np.linalg.norm(0.9 * base + 0.1 * tilt) ] * 6
    foreign = [ tilt ] * 2
    q = main + foreign
    monkeypatch.setattr(vp, "_embed", lambda s: q.pop(0))
    vp.start_enroll()
    for p in main:
        vp.process(np.zeros(12000, np.float32))
    assert vp.count()[0] == 6
    for p in foreign:
        vp.process(np.zeros(12000, np.float32))      # 湊滿 8 → 完成
    assert not vp.enrolling and vp.has_profile()
    with np.load(vp.path) as z:
        prof = z["profile"]
    # profile 應該貼主人群（剔走外人段）：同 base 夾、同 tilt 唔夾
    assert float(prof @ base) > 0.9
    assert abs(float(prof @ tilt)) < 0.2


def test_enroll_then_gate(tmp_path):
    vp = VoicePrint(tmp_path)
    yue = read16k("yue.wav")
    zh = read16k("zh.wav")  # 唔同 put 嘅 recording fixture

    # 未登記：全部放行
    ok, score = vp.process(yue[:16000])
    assert ok and score == -1.0

    vp.start_enroll()
    enroll_segs = segs(yue, ENROLL_TARGET)
    assert len(enroll_segs) >= ENROLL_TARGET, "yue.wav 唔够 8 段登記料"
    for s in enroll_segs:
        ok, _ = vp.process(s)
        assert ok, "登記階段要照放行（照常出字）"
    assert vp.progress() == "locked"
    assert vp.has_profile()
    assert (tmp_path / "voiceprint.npz").exists()

    # 同一把聲嘅另外段（yue 中間 held-out）→ 通過
    ok, score = vp.process(yue[30000:45000])
    assert ok and score >= THRESHOLD, f"同人應該過：{score}"

    # 唔同把聲 → 拒
    ok2, score2 = vp.process(zh[20000:35000])
    assert not ok2 and score2 < THRESHOLD, f"唔同人應該丟：{score2}"


def test_profile_reload_from_disk(tmp_path):
    vp = VoicePrint(tmp_path)
    yue = read16k("yue.wav")
    vp.start_enroll()
    for s in segs(yue, ENROLL_TARGET):
        vp.process(s)
    vp2 = VoicePrint(tmp_path)  # 新實例＝重啟程序
    assert vp2.has_profile()
    ok, score = vp2.process(yue[30000:45000])
    assert ok and score >= THRESHOLD


def test_short_segment_always_passes(tmp_path):
    vp = VoicePrint(tmp_path)
    yue = read16k("yue.wav")
    for s in segs(yue, ENROLL_TARGET):
        vp.process(s)
    ok, score = vp.process(yue[:4000])  # 0.25s 太短：唔 gate（免誤殺）
    assert ok and score == -1.0


def test_no_profile_no_enroll_skips_model(tmp_path):
    # 未登記、都唔係登記緊：唔應該載模型算 embedding（慳 RAM/CPU）
    vp = VoicePrint(tmp_path)
    yue = read16k("yue.wav")
    ok, score = vp.process(yue[30000:45000])
    assert ok and score == -1.0
    assert vp._ext is None, "唔使登記時唔應該載咗聲紋模型"


def test_progress_callback_and_cancel(tmp_path):
    vp = VoicePrint(tmp_path)
    seen = []
    vp.on_progress = lambda n, t, done: seen.append((n, t, done))
    yue = read16k("yue.wav")
    vp.start_enroll()
    parts = segs(yue, ENROLL_TARGET)
    for s in parts[:3]:
        vp.process(s)
    assert [e[0] for e in seen] == [1, 2, 3] and all(not e[2] for e in seen)
    vp.cancel_enroll()
    assert vp.progress() == "empty"
    seen.clear()
    vp.start_enroll()          # 重新登記：由 1 再數
    for s in parts:
        vp.process(s)
    assert seen[-1] == (ENROLL_TARGET, ENROLL_TARGET, True)
    assert vp.progress() == "locked"


# ---- App 層：gate 拒絕 → 唔認字、唔寫字、波波唔入 recognizing ----
class _FakeVP:
    def __init__(self, allow, score):
        self.allow, self.score = allow, score
        self.calls = 0
        self.enrolling = False

    def process(self, samples):
        self.calls += 1
        return self.allow, self.score


def _make_vp_app(allow, score):
    import logging

    import numpy as np

    from pcinput.app import App
    from pcinput.settings import Settings
    from pcinput.vad import Segment

    calls = {"transcribe": 0}

    class Orb:
        def __init__(self):
            self.states = []

        def set_state(self, n, level=0.0, caption=None):
            self.states.append(n)

        def hide(self):
            pass

        def show_at(self, hwnd):
            pass

    class Inj:
        def inject_text(self, t, e):
            from pcinput.inject import InjectResult

            return InjectResult.OK

    settings = Settings()
    settings.voiceprint_enabled = True
    orb = Orb()
    seen = {}

    def transcribe(x):
        calls["transcribe"] += 1
        return "<|zh|>你好"

    seen["seg"] = Segment(start_s=0.0, end_s=1.0,
                          samples=np.zeros(16000, dtype=np.float32))
    vp = _FakeVP(allow, score)
    app = App(settings=settings, orb=orb, injector=Inj(),
              runner_factory=lambda d: None, transcribe_fn=transcribe,
              logger=logging.getLogger("t_vp"), voiceprint=vp)
    app.state = "listening"
    return app, vp, orb, calls, seen["seg"]


def test_app_gate_rejects_other_voice():
    app, vp, orb, calls, seg = _make_vp_app(allow=False, score=0.21)
    app.on_segment(seg)
    assert vp.calls == 1
    assert calls["transcribe"] == 0  # 唔入 ASR
    assert "recognizing" not in orb.states  # 波波都冇跳


def test_app_gate_allows_owner():
    app, vp, orb, calls, seg = _make_vp_app(allow=True, score=0.82)
    app.on_segment(seg)
    assert calls["transcribe"] == 1


def test_app_disabled_gate_no_call():
    app, vp, orb, calls, seg = _make_vp_app(allow=False, score=0.2)
    app.settings.voiceprint_enabled = False
    app.on_segment(seg)
    assert vp.calls == 0
    assert calls["transcribe"] == 1  # 未開鎖定：照舊出字


def test_app_enrolling_collects_even_when_orb_hidden():
    # 用戶 12-07 自動登記（冇表仔）：state=hidden（唔喺輸入位）都要收段抽
    # 聲紋—8 段嚟自任何時候；唔喺輸入位就唔寫字（正常 focus 邏輯）。
    app, vp, orb, calls, seg = _make_vp_app(allow=True, score=0.9)
    vp.enrolling = True
    app.state = "hidden"
    app.on_segment(seg)
    assert vp.calls == 1               # 登記照收（hidden 都收）
    assert calls["transcribe"] == 0    # 唔喺輸入位＝唔認字寫入


def test_enroll_listening_passes_normal_flow(self_dummy=None):
    """登記中但喺輸入位（LISTENING）：照常出字寫入（『講嘢照常出字』）＋
    照收登記段；冇表仔冇 on_enroll_heard。"""
    app, vp, orb, calls, seg = _make_vp_app(allow=True, score=0.9)
    vp.enrolling = True
    app.state = "listening"
    app.on_segment(seg)
    assert vp.calls == 1
    assert calls["transcribe"] == 1    # 照常認字
    assert "recognizing" in orb.states  # 照入寫入流程


def test_enroll_keep_capture_survives_focus_loss():
    # 用戶第4次投訴根因：表仔搶 focus → _delayed_hide → runner.stop()
    # → 登記期間咪高峰根本冇收音（講乜都冇反應、pip 永遠 0/8）
    import logging
    from types import SimpleNamespace

    from pcinput.app import App
    from pcinput.settings import Settings

    class R:
        def __init__(self):
            self.starts = 0
            self.stops = 0

        def start(self):
            self.starts += 1

        def stop(self):
            self.stops += 1

        def is_running(self):
            return self.starts > self.stops

    class Orb:
        def show_at(self, h):
            pass

        def hide(self):
            pass

        def set_state(self, n, level=0.0, caption=None):
            pass

    vp = _FakeVP(True, 0.7)
    vp.enrolling = True
    r, s = R(), Settings()
    s.listening_enabled = True
    s.voiceprint_enabled = True
    app = App(settings=s, orb=Orb(), injector=None,
              runner_factory=lambda d: r, transcribe_fn=lambda x: "",
              logger=logging.getLogger("t_keep"), voiceprint=vp)
    app.on_startup()                   # 開機接返登記場景：即刻開始收波
    assert r.starts == 1 and r.stops == 0
    info = SimpleNamespace(hwnd=123, host=123, title="t", control_type=50004)
    app.on_edit_focus(info)            # 用戶撳輸入位（orb show）
    app.on_edit_focus(None)            # 表仔搶前景 → 判决報 None（即刻收模型）
    assert r.stops == 0                # 登記中：唔准停
    vp.enrolling = False               # 登記完成
    app.set_keep_capture(False)
    assert r.stops == 1                # 收返 focus 主導


def test_app_not_enrolling_hidden_still_drops():
    app, vp, orb, calls, seg = _make_vp_app(allow=True, score=0.9)
    vp.enrolling = False
    app.state = "hidden"
    app.on_segment(seg)
    assert vp.calls == 0               # 冇登記 → 照舊收波即丢（唔做白工）
    assert calls["transcribe"] == 0
