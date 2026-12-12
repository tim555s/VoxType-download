"""App 狀態機：OFF / HIDDEN / IDLE / LISTENING / RECOGNIZING / WRITING。

組件全部注入（sentinel 回調、orb、injector、runner_factory、transcribe_fn），
方便 fake 測試；真組件喺 main.py 紐埋一齊。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

import numpy as np

from pcinput.focus import EditInfo
from pcinput.inject import InjectResult
from pcinput.post import finalize as default_finalize, is_junk
from pcinput.settings import Settings, save_settings

STATE_OFF = "off"
STATE_HIDDEN = "hidden"
STATE_IDLE = "idle"
STATE_LISTENING = "listening"
STATE_RECOGNIZING = "recognizing"
STATE_WRITING = "writing"


class AudioRunner:
    """咪高峰線程：read_chunk → VAD → Segment 回調；level 俾圓球舞。"""

    def __init__(
        self,
        on_segment: Callable,
        on_level: Callable[[float], None],
        on_error: Callable[[str], None],
        device: Optional[int] = None,
        end_silence_s: float = 0.6,
    ):
        self._on_segment = on_segment
        self._on_level = on_level
        self._on_error = on_error
        self._device = device
        self._end = end_silence_s
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        # 咪高峰靜默偵測（裝置喺但完全冇聲，例如硬件靜音）：App 之後 set 回調
        self.on_silent_mic: Optional[Callable[[], None]] = None
        self._silent_warned = False

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        from pcinput.audio import NoMicError, open_mic
        from pcinput.vad import SentenceSegmenter

        try:
            src = open_mic(self._device)
            seg = SentenceSegmenter(end_silence_s=self._end)
        except (NoMicError, Exception) as e:  # noqa: BLE001
            self._on_error(str(e))
            return
        try:
            t0 = time.perf_counter()
            peak = 0.0
            # 音頻心跳 log（用戶 12-08 14:3x『成日聽唔到』py-spy 實錄：ORT
            # VAD 推理偶爾 deadlock＝線程卡死喺 feed 入面＝咪有數據但永遠
            # 切唔出段）：每 60 秒 log 一次 chunk/段 計數—卡死嘅話 log 即刻
            # 停跳，一眼見到「收到聲但 VAD 冇段」
            n_chunk = n_seg = 0
            t_hb = time.perf_counter()
            while not self._stop.is_set():
                try:
                    chunk = src.read_chunk()
                    if chunk is None:
                        break
                    seg.feed(chunk)
                    n_chunk += 1
                    rms = float(np.sqrt(np.mean(chunk * chunk)))
                    if rms > peak:
                        peak = rms
                    # pow() 唔會觸發 Cython 嘅 complex 推斷（**0.65 佢當負數會變複數）
                    self._on_level(min(1.0, pow(rms * 30.0, 0.65)))  # 細聲都照應
                    if (not self._silent_warned and peak < 0.004
                            and time.perf_counter() - t0 > 30.0):
                        self._silent_warned = True
                        if self.on_silent_mic:
                            self.on_silent_mic()
                    s = seg.pop_segment()
                    if s is not None:
                        n_seg += 1
                        self._on_segment(s)
                    if time.perf_counter() - t_hb > 60.0:
                        logging.getLogger("pcinput").info(
                            "音頻心跳：過去 60 秒收 %d chunk／切 %d 段", n_chunk, n_seg)
                        n_chunk = n_seg = 0
                        t_hb = time.perf_counter()
                except Exception as e:  # noqa: BLE001
                    # 單次幀/識別錯誤唔准殺死收音線程（windowed exe 冇 stderr，無聲死最致命）
                    logging.getLogger("pcinput").warning("音頻循環異常（繼續跑）：%s", e)
        finally:
            try:
                src.close()
            except Exception:
                pass

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            # 喺 runner 自己線程入面回調過嚟（mic error → on_mic_error → stop）
            # 嗰陣 join 自己會 RuntimeError 中斷成條鏈（用戶『收唔到音自動恢復』
            # 實錄）：跳過 join，_loop 自己會完
            self._thread.join(timeout=2)

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


class App:
    def __init__(
        self,
        settings: Settings,
        orb,
        injector,
        runner_factory: Callable[[Optional[int]], object],
        transcribe_fn: Callable[[np.ndarray], str],
        finalize_fn: Callable[[str, bool], str] = default_finalize,
        logger: Optional[logging.Logger] = None,
        voiceprint=None,
        denoise=None,
    ):
        self.settings = settings
        self.orb = orb
        self.injector = injector
        self.runner_factory = runner_factory
        self.transcribe_fn = transcribe_fn
        self.finalize_fn = finalize_fn
        self.voiceprint = voiceprint  # pcinput.speaker.VoicePrint（商用聲紋鎖定）
        self.denoise = denoise        # pcinput.denoise.Denoiser（GTCRN，預設開）
        self.log = logger or logging.getLogger("pcinput")
        self.tray_notify: Callable[[str, str], None] = lambda t, m: None
        self.tray_update: Callable[[], None] = lambda: None
        self._keep_capture = False  # 聲紋登記期間：咪高峰唔准停收波

        self.state = STATE_IDLE if settings.listening_enabled else STATE_OFF
        self.current_info: Optional[EditInfo] = None
        self.runner = runner_factory(settings.mic_device)
        self._wire_runner(self.runner)
        self._manual = False
        self._last_edit_t = 0.0   # 上次 show 喺輸入位嘅時間（防抖用）
        self._caption_timer: Optional[threading.Timer] = None
        self._lock = threading.RLock()
        # 收音心跳 watchdog（用戶 12-08 14:3x『成日聽唔到』py-spy 實錄：
        # onnxruntime VAD 推理偶爾 deadlock＝咪線程生住但永遠切唔出段）：
        # runner 運行中但 90 秒冇 on_level 心跳＝判定卡死，自動拆線程重裝
        self._mic_beat = time.monotonic()
        threading.Thread(target=self._mic_watchdog, daemon=True).start()
        # 波波雙撳＝暫停/恢復聆聽（用戶 12-07：『double kick 佢嗰陣時就會
        # 暫時關閉聆聽…再 double click 就會開返聆聽』）
        if hasattr(self.orb, "on_double_click"):
            self.orb.on_double_click = self.toggle_pause

    # ---- 起動 ----
    def on_startup(self) -> None:
        self.log.info("app 啟動，聆聽=%s", "開" if self.settings.listening_enabled else "關")
        if self._vp_enrolling():
            # 開機自動接返登記（或未登記完就重啟）：mic 要即刻收波，
            # 等唔及用戶撳輸入位
            self.set_keep_capture(True)

    # ---- 聲紋登記：收波 override ----
    def _vp_enrolling(self) -> bool:
        vp = self.voiceprint
        return (vp is not None
                and getattr(self.settings, "voiceprint_enabled", False)
                and getattr(vp, "enrolling", False))

    def _cap(self, text):
        """字幕開關（用戶 12-08 12:1x：『喺設定加多個選項—精靈球下面嘅
        字幕可以設定開關』）：關＝回 ''（orb 打字機語義：''=即刻清走現有
        字幕），任何新字幕都唔會再出。"""
        if not getattr(self.settings, "caption_enabled", True):
            return ""
        return text

    def _vp_caption(self) -> Optional[str]:
        """登記進度字幕（用戶 12-07 16:55：『喺個精靈球度有鎖定聲紋嘅
        percentage』）：波波下面寫「聲紋 3/8」。"""
        vp = self.voiceprint
        if vp is not None and getattr(self.settings, "voiceprint_enabled",
                                      False) and getattr(vp, "enrolling",
                                                         False):
            try:
                n, tgt = vp.count()
                return f"聲紋 {n}/{tgt}"
            except Exception:  # noqa: BLE001
                pass
        return None

    def set_keep_capture(self, on: bool) -> None:
        """登記開始/完：runner 唔跟 focus 收波（表仔搶前景唔算離開輸入位）。
        教訓（用戶第4次投訴根因）：runner 淨係 input focus 先 start，表仔一彈
        focus 走（判决報 None）→ 即刻 runner.stop() → 登記期間冇收音。
        keep_capture 就係防呢個：登記中表仔搶前景照收。"""
        with self._lock:
            self._keep_capture = bool(on)
            if self._keep_capture:
                self.runner.start()
                self.log.info("聲紋登記：咪高峰保持收波（表仔搶前景照收）")
            elif self.state not in (STATE_LISTENING, STATE_RECOGNIZING,
                                    STATE_WRITING):
                self.runner.stop()

    # ---- focus 事件（focus.py 新判決模型直接俅結果：show / 即刻 hide）----
    def on_edit_focus(self, info: Optional[EditInfo], host: int = 0,
                      hard: bool = False) -> None:
        with self._lock:
            if info is None:
                # 新模型冇 0.6 秒計時／抑制：focus.py 已經喺 click/換窗一刻用
                # 零滞後 hwndFocus 判決過，行到呢度＝確定離開→即刻收（用戶：
                # 「出現同消失嘅時間好含糊」→ 改「撳邊就判邊，即刻見分曉」）
                if self.current_info is not None:
                    self.log.info("離開輸入位（即刻收埋）")
                    self.current_info = None
                    if not self._keep_capture:
                        self.runner.stop()
                    self.orb.hide()
                    if self.state != STATE_OFF:
                        self.state = STATE_HIDDEN
                return
            if (self.current_info is None
                    or self.current_info.hwnd != info.hwnd):
                self.log.info("偵測到輸入位：%s（hwnd=%s host=%s type=%s）",
                              (info.title or "")[:40], info.hwnd, info.host,
                              info.control_type)
            self.current_info = info
            self._last_edit_t = time.monotonic()
            if self.state == STATE_OFF:
                return  # pause 中：唔 show 唔 start
            self.orb.show_at(info.hwnd or info.host)
            if self.state in (STATE_RECOGNIZING, STATE_WRITING):
                return  # 辨識/寫入緊：唔好改狀態（注入用開工時嘅 snapshot）
            self.runner.start()
            self.state = STATE_LISTENING
            self.orb.set_state("listening", 0.0, caption=self._cap(self._vp_caption()))

    # ---- 音頻層 ----
    def _mic_watchdog(self) -> None:
        # 每 15 秒檢查：runner 運行緊就應該每 chunk 都 beat 一次（無論有
        # 冇人講嘢）。90 秒冇 beat＝條線大概率死窒喺 VAD/ORT 入面—
        # 拆走重裝（新 stream＋新 VAD session＝deadlock 一泵清走）
        while True:
            time.sleep(15.0)
            self._mic_check()

    def _mic_check(self) -> None:
        try:
            if (self.runner.is_running()
                    and time.monotonic() - self._mic_beat > 90.0):
                self.log.warning(
                    "收音線程 90 秒冇心跳（VAD/ORT 疑似窒住）—自動重裝")
                self._mic_beat = time.monotonic()  # 防連環重裝
                self.runner.stop()
                self.runner.start()
        except Exception:  # noqa: BLE001
            self.log.exception("收音線程自動重裝失敗")

    def on_level(self, level: float) -> None:
        self._mic_beat = time.monotonic()
        if self.state == STATE_LISTENING:
            self.orb.set_state("listening", level, caption=self._cap(self._vp_caption()))

    def on_mic_error(self, msg: str) -> None:
        self.log.warning("咪高峰問題：%s", msg)
        with self._lock:
            self.state = STATE_OFF
            self.runner.stop()
            self.orb.hide()
        self.tray_update()
        self.tray_notify("VoxType：搵唔到麥克風", msg + "（插好咪高峰之後用系統匣「繼續聆聽」）")

    # ---- 一段話 → （降噪）→ （聲紋 gate／自動登記）→ 認字 → 寫入 ----
    def on_segment(self, seg) -> None:
        # 降噪先（用戶 12-07：『降低噪音令聆聽更加準確』）：聲紋 embedding
        # 同 SenseVoice 都食乾淨聲；settings.denoise_enabled 預設 True。
        if (self.denoise is not None
                and getattr(self.settings, "denoise_enabled", True)):
            seg.samples = self.denoise.clean(seg.samples)
        vp = self.voiceprint
        vp_on = vp is not None and getattr(self.settings, "voiceprint_enabled",
                                           False)
        # 登記（用戶 12-07：『直接分析用家聲音…唔使額外輸入』）：enrolling
        # 時先收段抽 embedding（state=hidden 即唔喺輸入位都要收—自動登記
        # 嘅段嚟自任何時候），之後照正常流程＝講嘢照常出字，湊滿自動成檔。
        if vp_on and getattr(vp, "enrolling", False):
            vp.process(seg.samples)
        with self._lock:
            if self.state not in (STATE_LISTENING, STATE_IDLE):
                return
            target = self.current_info  # snapshot：之後 focus 換咗欄都照返呢個目標判
        if vp_on and not getattr(vp, "enrolling", False):
            ok_vp, score = vp.process(seg.samples)
            if not ok_vp:
                self.log.info("聲紋唔夾（cos=%.2f），呢段丟咗（唔認字）", score)
                # 連環拒＝好可能把聲變咗（病聲/咪高峰/換環境）：提醒重建，
                # 唔好用家以為「鎖定失效」（用戶 12-07 20:1x 體驗根因）
                self._vp_rejects = getattr(self, "_vp_rejects", 0) + 1
                if self._vp_rejects % 5 == 0 and self.tray is not None:
                    try:
                        self.tray.notify(
                            f"連環 {self._vp_rejects} 段聲紋唔夾—可能你把聲變咗，"
                            "系統匣選單撳「自動重建聲紋」即可更新")
                    except Exception:  # noqa: BLE001
                        pass
                return
            self._vp_rejects = 0
            # 低置信通過觀察鏡（用戶 12-08 15:2x）：刚過 0.38 门槛 0.15 以內
            # ＝貼地過（可能係其他人把聲），log 低嚟手便肉眼trace
            if 0.0 <= score < 0.53:
                self.log.info("聲紋低置信通過 cos=%.2f（接近門檻）", score)
        with self._lock:
            self.state = STATE_RECOGNIZING
        self.orb.set_state("recognizing")
        try:
            raw = self.transcribe_fn(seg.samples)
        except Exception as e:  # noqa: BLE001
            self.log.error("認字失敗：%s", e)
            self._back_to_listening()
            return
        out = self.finalize_fn(raw, self.settings.written_mode,
                               getattr(self.settings, "strip_punctuation", False),
                               getattr(self.settings, "output_script", "hant"))
        if not out.strip() or is_junk(out):
            self.log.info("junk／空結果，跳過（raw=%r）", raw[:80])
            self._back_to_listening()
            return
        with self._lock:
            self.state = STATE_WRITING
        self.orb.set_state("writing", 1.0, self._cap(out[:60]))
        info = target
        if info is None:
            from pcinput.inject import focused_edit_info

            info = focused_edit_info()
        res = (
            self.injector.inject_text(out, info)
            if info is not None
            else InjectResult.FOCUS_LOST
        )
        if res == InjectResult.FOCUS_LOST:
            self.log.warning("唔喺輸入位，丟咗：%r", out[:60])
            self.orb.set_state("writing", 0.0, "（而家唔喺輸入框，冇寫入）")
            self._schedule_caption_clear(5.0)
        elif res == InjectResult.OK:
            self.log.info("寫入成功：%r", out[:60])
        else:
            self.log.error("寫入失敗：%s", res)
        self._back_to_listening()

    def _back_to_listening(self) -> None:
        with self._lock:
            if self._manual:
                self._manual = False
                if not self.settings.listening_enabled:
                    self.runner.stop()
                    self.state = STATE_IDLE
                    self.orb.set_state("paused", 0.0)  # 單句用完返返灰波
                    return
            self.state = STATE_LISTENING
            self.orb.set_state("listening", 0.0, caption=self._cap(self._vp_caption()))

    def _schedule_caption_clear(self, seconds: float) -> None:
        if self._caption_timer:
            self._caption_timer.cancel()

        def clear():
            if self.state in (STATE_LISTENING, STATE_WRITING, STATE_IDLE):
                self.orb.set_state("listening", 0.0, caption=self._cap(self._vp_caption()))

        self._caption_timer = threading.Timer(seconds, clear)
        self._caption_timer.daemon = True
        self._caption_timer.start()

    # ---- 控制 ----
    def toggle_pause(self) -> None:
        with self._lock:
            self.settings.listening_enabled = not self.settings.listening_enabled
            save_settings(self.settings)
            if not self.settings.listening_enabled:
                self.state = STATE_OFF
                self.runner.stop()
                # 用戶 12-07：暫停（雙撳波波／hotkey／選單都一樣）＝波波唔走，
                # 變灰常駐＝一眼知緊暫停緊；再雙撳波波／hotkey／選單開返。
                self.orb.show_paused()
            else:
                self.state = STATE_IDLE
                self.orb.wake()
                if self.current_info is not None:
                    self.on_edit_focus(self.current_info)
                else:
                    self.orb.hide()
        self.tray_update()
        self.log.info("聆聽切換：%s", "開" if self.settings.listening_enabled else "關")

    def manual_once(self) -> None:
        """手動單句（push-to-talk 版）：pause 中都准用一次。"""
        self.log.info("手動單句聆聽啟動")
        with self._lock:
            self._manual = True
            if self.current_info is None:
                from pcinput.inject import focused_edit_info

                self.current_info = focused_edit_info()
            if self.current_info is not None:
                self.orb.show_at(self.current_info.hwnd)
            self.runner.start()
            self.state = STATE_LISTENING
            self.orb.set_state("listening", 0.0, caption=self._cap(self._vp_caption()))

    def toggle_written(self) -> None:
        with self._lock:
            self.settings.written_mode = not self.settings.written_mode
            save_settings(self.settings)
        self.tray_update()
        self.log.info("書面語模式：%s", "開" if self.settings.written_mode else "關")

    def pick_mic(self, device_index: int) -> None:
        self.settings.mic_device = device_index
        save_settings(self.settings)
        with self._lock:
            running = self.runner.is_running()
            self.runner.stop()
            self.runner = self.runner_factory(device_index)
            self._wire_runner(self.runner)
            if running and self.state in (STATE_LISTENING, STATE_RECOGNIZING, STATE_WRITING):
                self.runner.start()

    def _wire_runner(self, runner) -> None:
        if hasattr(runner, "on_silent_mic"):
            runner.on_silent_mic = self.on_mic_silent

    def on_mic_silent(self) -> None:
        """裝置喺度但 30 秒完全冇聲（例如咪硬件靜音）→ 話畀用戶知。"""
        self.log.warning("咪高峰 30 秒無聲（peak<0.004）：可能硬件靜音/私隱設定閂咪")
        self.tray_notify(
            "VoxType：咪高峰似乎冇聲",
            "講嘢試下；冇反應就檢查咪制/Windows 私隱（設定→私隱→麥克風），"
            "或喺托盤「選擇麥克風」換一個裝置",
        )

    def shutdown(self) -> None:
        self.runner.stop()
