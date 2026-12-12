"""VoxType（原 pcinput）設定：存 / 讀 %APPDATA%\\VoxType\\settings.json。"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

log = logging.getLogger("pcinput")


@dataclass
class Settings:
    listening_enabled: bool = True
    written_mode: bool = False
    # 0.6→0.45：用戶要求「一路講一路出字」— 短停顿就切段注入（假串流）
    end_silence_s: float = 0.45
    orb_corner: str = "bc"  # 用戶裁決：底部中間（tl/tr/bl/br/bc/tc 都得）
    orb_pos: Optional[list] = None  # 用戶拖過：球心 DIP [x, y]（有值就唔用 corner）
    youtube_url: str = "https://www.youtube.com/@852timHKS"
    # 寫入前刪走標點（，。！？,.!? 等）；用戶喺托盤選單切換
    strip_punctuation: bool = False
    output_script: str = "hant"  # hant=港式繁體（s2hk，現行）/ hans=簡體輸出  # 用戶嘅 YouTube 頻道（選單入口）
    # 商用版：聲紋鎖定—開咗之後淨係認登記咗嘅把聲（首次自動登記 8 段）
    voiceprint_enabled: bool = False
    denoise_enabled: bool = True   # GTCRN 降噪（VAD 分段後、聲紋/認字前）
    caption_enabled: bool = True   # 波波下面字幕（用戶 12-08 12:1x 要求可開關）
    mic_device: Optional[int] = None
    asr_lang: str = "auto"
    autostart: bool = False
    hotkey_pause: str = "ctrl+shift+space"
    hotkey_manual: str = "alt+shift+space"


def _path() -> Path:
    return Path(os.environ["APPDATA"]) / "VoxType" / "settings.json"


def load_settings() -> Settings:
    """檔唔存在就寫出預設；JSON 壞就 log 一行並 fallback 預設。"""
    p = _path()
    if not p.exists():
        s = Settings()
        save_settings(s)
        return s
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError(f"settings.json 頂層唔係 object：{type(data)}")
        known = {f.name for f in dataclasses.fields(Settings)}
        return Settings(**{k: v for k, v in data.items() if k in known})
    except (json.JSONDecodeError, OSError, TypeError) as e:
        log.warning("settings.json 讀取失敗（settings fallback 預設）：%s", e)
        return Settings()


def save_settings(s: Settings) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(dataclasses.asdict(s), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
