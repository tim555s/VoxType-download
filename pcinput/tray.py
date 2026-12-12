"""開機自啟（HKCU Run）。系統匣已改用 GlassTray（trayglass.py，純 Win32）。"""
from __future__ import annotations

import sys
import winreg
from pathlib import Path
from typing import Optional

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def set_autostart(enabled: bool, value_name: str = "VoxType", command: Optional[str] = None) -> None:
    """HKCU Run 寫/刪一個值。frozen（exe）直接用自身路徑；開發模式用 pythonw＋main.py。
    （改名 pcinput→VoxType：每次順手清走舊值名）"""
    if command is None:
        if getattr(sys, "frozen", False):
            command = f'"{Path(sys.executable).resolve()}"'
        else:
            # 開發模式：用 repo 根下嘅 run_dev.py launcher（直接指 main.py 會 import 唔到 package）
            launcher = Path(__file__).resolve().parent.parent / "run_dev.py"
            pyw = Path(sys.executable).with_name("pythonw.exe")
            exe = pyw if pyw.exists() else Path(sys.executable)
            command = f'"{exe}" "{launcher}"'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, value_name, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(k, value_name)
            except FileNotFoundError:
                pass
        if value_name != "pcinput":  # 舊名殘留一次過清走
            try:
                winreg.DeleteValue(k, "pcinput")
            except FileNotFoundError:
                pass


