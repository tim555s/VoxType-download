"""pcinput 入口：单實例、滾動日誌、開機自啟、紐件裝配。

架構定死：pywebview 6 規定 GUI loop 喺 main thread → main thread 淨係做
orb.run_gui()；focus/hotkey/audio/tray 全部 worker 線程。
"""
from __future__ import annotations

import faulthandler
import gc
import logging
import logging.handlers
import os
import sys
import threading
import time
from pathlib import Path

APPDATA = Path(os.environ.get("APPDATA", ".")) / "VoxType"
_LEGACY_APPDATA = Path(os.environ.get("APPDATA", ".")) / "pcinput"


def _migrate_legacy() -> None:
    """pcinput → VoxType 改名遷移：settings.json 一次過搬過去（舊檔保留）。"""
    try:
        if not (APPDATA / "settings.json").exists() and (_LEGACY_APPDATA / "settings.json").exists():
            APPDATA.mkdir(parents=True, exist_ok=True)
            import shutil

            shutil.copy2(_LEGACY_APPDATA / "settings.json", APPDATA / "settings.json")
    except OSError:
        pass


def _setup_logging() -> logging.Logger:
    APPDATA.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("pcinput")
    logger.setLevel(logging.INFO)
    h = logging.handlers.RotatingFileHandler(
        APPDATA / "VoxType.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.handlers = [h]
    return logger


def _single_instance() -> bool:
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW(None, False, "VoxType-single")
    return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def _messagebox(text: str, title: str = "VoxType") -> None:
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 | 0x40000)  # MB_ICONERROR|MB_TOPMOST


def _cleanup_junk() -> None:
    """開機自執（用戶 12-08 14:4x：『會唔會自己產生緩存越堆越大令效率慢』）：
    - faulthandler.log 冇 rotate（每次 crash 都 append 一大棧）→ 過 2MB 即截
    - APPDATA/shots（orb --shot 除錯截圖）保留 7 日，過期即刪
    （VoxType.log 本身已 RotatingFileHandler 1MB×5 有上限，唔使郁）"""
    try:
        p = APPDATA / "faulthandler.log"
        if p.exists() and p.stat().st_size > 2_000_000:
            p.write_text("--- faulthandler.log 已截（上限 2MB）---\n",
                         encoding="utf-8")
    except OSError:
        pass
    try:
        cutoff = time.time() - 7 * 86400
        for f in (APPDATA / "shots").glob("*.png"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _janitor() -> None:
    """定時_auto_清理（用戶 12-08 14:4x：『最好自動清理，唔使人手』）：
    開機清一次＋之後每 6 個鐘再清一次＝長期唔關機都唔會越堆越大."""
    while True:
        time.sleep(6 * 3600)
        _cleanup_junk()


def main() -> int:
    _migrate_legacy()
    _cleanup_junk()
    threading.Thread(target=_janitor, daemon=True).start()
    logger = _setup_logging()
    try:
        # windowed exe 冇 console（sys.stderr 可以係 None）→ faulthandler 固定接去檔案
        _fh = open(APPDATA / "faulthandler.log", "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_fh)
    except Exception:
        try:
            if sys.stderr is not None:
                faulthandler.enable()
        except Exception:
            pass
    if not _single_instance():
        # 用戶再雙擊 exe 要畀到明顯交代（唔係靜靜地走）
        _messagebox("VoxType 已經喺度運行緊（搵托盤圓形 icon）。\n要重啟請先右鍵托盤 icon → 結束 VoxType。")
        logger.info("已經有一個 VoxType 喺度，離開")
        return 0

    from pcinput.orb import OrbUI

    from pcinput.app import App, AudioRunner, STATE_IDLE
    from pcinput.asr import load_sensevoice
    from pcinput.focus import FocusSentinel
    from pcinput.hotkey import GlobalHotkeys
    from pcinput.inject import make_injector
    from pcinput.settings import load_settings
    from pcinput.tray import set_autostart
    from pcinput.trayglass import GlassTray

    settings = load_settings()

    # 認字模型放喺 box：語言切換時換入新 recognizer，transcribe closure 唔使換
    _rec_box = {}

    def load_rec(lang: str):
        # num_threads=2（用戶 12-08 15:0x『轉語言又 lag』實錄）：呢部機得 4
        # 核，SenseVoice 開 4 threads 再計埋 VAD／GTCRN／聲紋各自嘅 ORT
        # session，switch 語言嗰陣新舊 session 短暫並存＝7+ 計算線程搶 4 核
        # ＝波波幀癲＋VAD 慢。int8 模型 2 threads RTF 都係 ~0.2，速度冇實感
        # 分別，但 CPU 争用細咗一半。
        _rec_box["rec"] = load_sensevoice(num_threads=2, language=lang)

    logger.info("載入紧認字模型（SenseVoice，語言=%s）...", settings.asr_lang)
    load_rec(settings.asr_lang)

    def transcribe(samples):
        r = _rec_box["rec"].transcribe(samples)
        return r.text if hasattr(r, "text") else str(r)

    orb = OrbUI(corner=settings.orb_corner, size_px=70,
                screenshot_dir=APPDATA / "shots")
    # 用戶拖波記憶位置（settings.orb_pos = DIP 球心）
    if settings.orb_pos:
        orb.set_manual_center(tuple(settings.orb_pos))

    def _save_settings_quiet() -> None:
        try:
            from pcinput.settings import save_settings

            save_settings(settings)
        except OSError:
            pass

    def orb_moved(pos) -> None:
        settings.orb_pos = list(pos)
        _save_settings_quiet()

    def reset_orb_pos() -> None:
        orb.set_manual_center(None)
        settings.orb_pos = None
        _save_settings_quiet()

    orb.on_moved = orb_moved
    injector = make_injector()

    # 商用聲紋鎖定（VoicePrint lazy load：未開鎖定唔載模型、唔食 RAM）
    from pcinput.speaker import ENROLL_TARGET, VoicePrint

    vp = VoicePrint(APPDATA, logger)

    # 登記＝直接分析用家聲音（用戶 12-07：『講話嗰陣已經有聲音文本，
    # 冇需要額外輸入』）：照常講嘢照常出字，自動收集頭 8 段成檔；
    # 讀句表仔整个撤走（enrollui 已刪），進度用托盤通知。
    def _vp_progress(n: int, target: int, done: bool) -> None:
        if done:
            # 登記完：收返 focus 主導嘅收波（timer 避開喺 runner 自己線程
            # 入面 join 自己 = RuntimeError）
            threading.Timer(2.0, app.set_keep_capture, (False,)).start()
            try:
                tray.notify("聲紋登記完成", "以後淨係認你把聲；其他人講嘢唔會進入輸入。")
            except Exception:  # noqa: BLE001
                pass

    vp.on_progress = _vp_progress

    # 登記中途 program 死咗/重啟：開緊鎖定但冇 profile → 自動接返收集
    # （App.on_startup 會照 _vp_enrolling 保持收波，冇表仔要彈）
    if settings.voiceprint_enabled and not vp.has_profile():
        vp.start_enroll()
        logger.info("聲紋鎖定開緊但未登記—照常講嘢自動收集 %d 段", ENROLL_TARGET)

    # GTCRN 降噪（用戶 12-07：『降低噪音令聆聽更加準確』）：VAD 段先clean
    # 聲先入聲紋/認字；settings.denoise_enabled 預設開，535KB 模型 RTF 0.03
    from pcinput.denoise import Denoiser

    denoiser = Denoiser(logger)

    # 前置 def（closure 到時先解 app/hotkeys 等名字，順序唔會炸）
    def app_on_segment(seg):
        app.on_segment(seg)

    def app_on_level(level):
        app.on_level(level)

    def app_on_mic_error(msg):
        app.on_mic_error(msg)
        # 用戶揀咗壞緊/開唔到嘅咪（例如 Realtek 俾人占用）→ 自動返系統預設，
        # 唔好成個 program 變「收唔到音」（用戶：『精靈球而家收唔到音』實錄
        # device=41 Invalid device）
        if settings.mic_device is not None and (
                "Invalid device" in msg or "not found" in msg
                or "open" in msg.lower()):
            bad = settings.mic_device
            settings.mic_device = None
            _save_settings_quiet()
            logger.warning("咪高峰 #%s 開唔到—自動改用系統預設咪高峰", bad)
            app.pick_mic(None)
            if settings.listening_enabled:
                app.state = STATE_IDLE
            tray.notify("已自動轉返預設咪高峰",
                        f"原本揀緊嘅咪 #{bad} 開唔到，而家用返系統預設。"
                        "要揀返其他咪請去托盤「選擇麥克風」。")

    def pick_mic_by_name(name: str) -> None:
        for idx, nm in _mic_inputs():
            if nm == name:
                app.pick_mic(idx)
                return

    def toggle_autostart() -> None:
        settings.autostart = not settings.autostart
        try:
            set_autostart(settings.autostart)
        except OSError:
            pass
        try:
            from pcinput.settings import save_settings

            save_settings(settings)
        except OSError:
            pass
        tray.autostart = settings.autostart
        tray.update_state()
        logger.info("開機自啟：%s", "開" if settings.autostart else "關")

    def toggle_strip() -> None:
        settings.strip_punctuation = not settings.strip_punctuation
        _save_settings_quiet()
        tray.stripped = settings.strip_punctuation
        logger.info("去除標點符號：%s", "開" if settings.strip_punctuation else "關")

    def toggle_caption() -> None:
        settings.caption_enabled = not settings.caption_enabled
        _save_settings_quiet()
        tray.caption = settings.caption_enabled
        logger.info("波波字幕：%s", "開" if settings.caption_enabled else "關")

    def pick_script(script: str) -> None:
        """輸出字形：hant=港式繁體 / hans=簡體（用戶要求設定欄）。"""
        settings.output_script = script
        _save_settings_quiet()
        tray.script = script
        logger.info("輸出字形：%s", "簡體" if script == "hans" else "港式繁體")

    def pick_voiceprint(on: bool) -> None:
        """商用聲紋鎖定：淨係認登記咗嘅把聲；首次開＝照常講嘢自動登記。"""
        settings.voiceprint_enabled = on
        _save_settings_quiet()
        tray.voiceprint = on
        if on:
            if not vp.has_profile():
                vp.start_enroll()
                logger.info("聲紋鎖定：未登記—照常講嘢自動收 %d 段完成登記",
                            ENROLL_TARGET)
                app.set_keep_capture(True)
                try:
                    tray.notify("聲紋自動登記開始",
                                f"照常講嘢用就得，淨採 {ENROLL_TARGET} 段"
                                "自動完成，唔使特別讀嘢。")
                except Exception:  # noqa: BLE001
                    pass
            else:
                logger.info("聲紋鎖定：開（淨係認登記咗嘅把聲）")
        else:
            if vp.enrolling:
                vp.cancel_enroll()
            vp.save()
            app.set_keep_capture(False)
            logger.info("聲紋鎖定：關")

    def re_enroll() -> None:
        """重建聲紋（換人用/換咪高峰）：即刻重新由日常講嘢收 8 段。
        未開鎖定會順便開。舊 profile 照用到新檔湊滿為止。"""
        vp.start_enroll()
        if not settings.voiceprint_enabled:
            settings.voiceprint_enabled = True
            _save_settings_quiet()
            tray.voiceprint = True
            logger.info("（順手開啟聲紋鎖定）")
        app.set_keep_capture(True)
        try:
            tray.notify("聲紋重新收緊",
                        f"照常講嘢就得，再收 {ENROLL_TARGET} 段自動換新檔。")
        except Exception:  # noqa: BLE001
            pass

    def switch_lang(lang: str) -> None:
        """用戶喺選單揀語言：存檔＋後台重載模型（SenseVoice 語言喺載入時
        固定，switch 就要重新 load；起線程做，選單唔會企埋）。"""
        settings.asr_lang = lang
        _save_settings_quiet()
        tray.lang = lang
        logger.info("切換認字語言：%s（後台重載模型）", lang)

        def _reload() -> None:
            try:
                old = _rec_box.get("rec")
                load_rec(lang)
                del old   # 明確釋放舊 ORT session（收返佢個線程池，
                #           唔好等 GC—4 核機慢一步就多一秒争用）
                gc.collect()
                logger.info("認字語言已切到：%s", lang)
            except Exception:
                logger.exception("模型重載失敗（保留舊語言）")

        threading.Thread(target=_reload, name="asr-reload", daemon=True).start()

    def open_folder() -> None:
        import os

        APPDATA.mkdir(parents=True, exist_ok=True)
        os.startfile(str(APPDATA))  # noqa: S606

    def quit_all() -> None:
        logger.info("用戶結束 VoxType")
        # 死锁保險：6 秒內收唔好都硬退出（用戶最憎撳結束走唔甩）
        def _force() -> None:
            logger.info("收工超過 6 秒，強制退出")
            for h in logger.handlers:
                try:
                    h.flush()
                except Exception:
                    pass
            os._exit(0)

        threading.Timer(6.0, _force).start()
        # 先拆 GUI（令 main thread 嘅 run_gui 返回），再拆後台；每步隔離錯誤
        steps = (
            (orb.shutdown, "orb"),
            (hotkeys.stop, "hotkeys"),
            (sentinel.stop, "sentinel"),
            (app.shutdown, "app"),
            (tray.stop, "tray"),
        )
        for fn, name in steps:
            try:
                fn()
                logger.info("已收：%s", name)
            except Exception as e:  # noqa: BLE001
                logger.warning("收起 %s 失敗：%s", name, e)

    app = App(
        settings=settings,
        orb=orb,
        injector=injector,
        runner_factory=lambda device: AudioRunner(
            on_segment=app_on_segment,
            on_level=app_on_level,
            on_error=app_on_mic_error,
            device=device,
            end_silence_s=settings.end_silence_s,
        ),
        transcribe_fn=transcribe,
        logger=logger,
        voiceprint=vp,
        denoise=denoiser,
    )

    tray = GlassTray(
        on_toggle_listen=app.toggle_pause,
        on_toggle_written=app.toggle_written,
        on_quit=quit_all,
        on_pick_mic=pick_mic_by_name,
        mic_names=[nm for _, nm in _mic_inputs()],
        on_toggle_autostart=toggle_autostart,
        on_open_folder=open_folder,
        on_reset_orb=reset_orb_pos,
        youtube_url=settings.youtube_url,
        on_toggle_strip=toggle_strip,
        on_pick_script=pick_script,
        script=settings.output_script,
        on_pick_lang=switch_lang,
        lang=settings.asr_lang,
        on_toggle_voiceprint=pick_voiceprint,
        on_re_enroll=re_enroll,
        voiceprint=settings.voiceprint_enabled,
        on_toggle_caption=toggle_caption,
        caption=settings.caption_enabled,
    )
    tray.autostart = settings.autostart
    tray.stripped = settings.strip_punctuation
    # （選單讓位機制已連碼一併撤走：選單冇 ✕＋最底「關閉設定頁面」行，
    #   波波郁到都冇嘢可遮；用戶 12:12 實錄抬升反令波波像「跳去中間」）
    app.tray_notify = tray.notify
    app.tray_update = lambda: tray.update_state(
        listening=settings.listening_enabled, written=settings.written_mode,
        caption=settings.caption_enabled
    )

    hotkeys = GlobalHotkeys({
        settings.hotkey_pause: app.toggle_pause,
        settings.hotkey_manual: app.manual_once,
    })

    # 開工
# 開機預熱 onnx 模型（用戶 12-08 13:0x『波波卡住』疑因：首次開波講嘢一刻先至
    # load campplus 28MB＋GTCRN＝4 核 office 機 CPU 瞬間打滿＝orb 幀癲。
    # 3 秒後背景 thread 一次過 load，首次使用冇 spike）
    def _warm_models() -> None:
        time.sleep(3.0)
        if settings.voiceprint_enabled:   # 開咗先預熱（唔使食多餘 RAM）
            try:
                vp._ensure_ext()
            except Exception as e:  # noqa: BLE001
                logger.warning("campplus 預熱失敗（首次使用會再試）：%s", e)
        if getattr(settings, "denoise_enabled", True):
            try:
                denoiser._ensure()
            except Exception as e:  # noqa: BLE001
                logger.warning("GTCRN 預熱失敗（首次使用會再試）：%s", e)

    threading.Thread(target=_warm_models, daemon=True).start()

    orb.start()  # 淨係起 window（未入 GUI loop）
    sentinel = FocusSentinel(on_edit_focus=app.on_edit_focus)
    sentinel.start()  # 之前漏咗呢步：hook/UIA 線程從未起過 → 圓球永遠唔會因焦點出現
    app.on_startup()
    tray.start()
    hotkeys.start()
    if settings.autostart:
        try:
            set_autostart(True)
        except OSError:
            pass
    try:
        if not _mic_inputs():
            app.on_mic_error("咪高峰清單係空")
        elif settings.mic_device is not None and not any(
                i == settings.mic_device for i, _ in _mic_inputs()):
            # 記低嘅咪而家唔喺度（插拔/驅動郁咗 index）→ 自動返預設，
            # 唔好一開波就「收唔到音」
            logger.warning("記低嘅咪高峰 #%s 而家唔喺清單—改用系統預設",
                           settings.mic_device)
            settings.mic_device = None
            _save_settings_quiet()
            app.pick_mic(None)
    except Exception:
        pass

    smoke = 0.0
    if "--smoke" in sys.argv:
        try:
            smoke = float(sys.argv[sys.argv.index("--smoke") + 1])
        except (IndexError, ValueError):
            smoke = 0.0
    if smoke <= 0:
        smoke = float(os.environ.get("PCINPUT_SMOKE_SECONDS", "0"))
    if smoke > 0:
        def autoquit():
            time.sleep(smoke)
            quit_all()
        threading.Thread(target=autoquit, daemon=True).start()

    try:
        orb.run_gui()  # 阻塞 main thread
    except KeyboardInterrupt:
        quit_all()
    app.shutdown()
    logger.info("VoxType 收工")
    for h in logger.handlers:
        try:
            h.flush()
        except Exception:
            pass
    # frozen exe：絕唔准 .NET/WebView2 非 daemon 線程拖住過程唔走
    os._exit(0)


def _mic_inputs():
    """輸入裝置 (PortAudio index, name)，同名只留第一個（WASAPI/MME/DirectSound
    會將同一隻咪列好幾次，用戶部機 24 條 → 去重先唔會撐爆選單）。"""
    try:
        import sounddevice as sd

        seen = set()
        out = []
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_input_channels", 0) > 0 and d["name"] not in seen:
                seen.add(d["name"])
                out.append((i, d["name"]))
        return out
    except Exception:
        return []


if __name__ == "__main__":
    sys.exit(main())
