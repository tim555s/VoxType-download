"""pcinput settings 測試（客戶字句繁中，呢度主要係測試行為）。"""
import json
import logging

import pytest

from pcinput import settings


@pytest.fixture()
def appdata(tmp_path, monkeypatch):
    """將 APPDATA 指去 tmp_path，測試唔會污染真實設定。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    return tmp_path / "VoxType"


def test_missing_file_returns_defaults_and_writes_json(appdata):
    s = settings.load_settings()
    assert s.listening_enabled is True
    assert s.end_silence_s == 0.45  # 用戶要求「一路講一路出字」：默認短段
    assert s.output_script == "hant"  # 默認港式繁體輸出
    assert s.voiceprint_enabled is False  # 聲紋鎖定要用戶/商用機主動開
    assert s.denoise_enabled is True      # GTCRN 降噪預設開（用戶 12-07）
    assert s.hotkey_pause == "ctrl+shift+space"
    assert s.hotkey_manual == "alt+shift+space"
    data = json.loads((appdata / "settings.json").read_text(encoding="utf-8"))
    assert data["asr_lang"] == "auto"


def test_save_then_load_roundtrip(appdata):
    s = settings.load_settings()
    s.listening_enabled = False
    s.end_silence_s = 0.45
    settings.save_settings(s)
    again = settings.load_settings()
    assert again.listening_enabled is False
    assert again.end_silence_s == 0.45


def test_corrupt_json_falls_back_to_defaults_with_log(appdata, caplog):
    (appdata / "settings.json").parent.mkdir(parents=True, exist_ok=True)
    (appdata / "settings.json").write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="pcinput"):
        s = settings.load_settings()
    assert s.listening_enabled is True
    assert any("settings" in r.message for r in caplog.records)
