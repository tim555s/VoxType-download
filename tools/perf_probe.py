"""CPU／RAM 量度（spec §8.4 守門：CPU ≤3%、RAM ≤1.5GB）：
起實 app（run_dev --smoke 40），開 Notepad 攞 focus 令圓球 show 緊（LISTENING），
對成個程序 tree（pythonw＋msedgewebview2 全部子程）抽樣 12 秒。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psutil  # noqa: E402

u = __import__("ctypes").windll.user32


def force_foreground(hwnd: int) -> None:
    k = ctypes.windll.kernel32
    fg = u.GetForegroundWindow()
    fg_tid = u.GetWindowThreadProcessId(fg, None)
    u.keybd_event(0x12, 0, 0, 0)
    u.keybd_event(0x12, 0, 2, 0)
    u.AttachThreadInput(k.GetCurrentThreadId(), fg_tid, True)
    u.SetForegroundWindow(hwnd)
    u.AttachThreadInput(k.GetCurrentThreadId(), fg_tid, False)


import ctypes  # noqa: E402


def main() -> int:
    np_proc = subprocess.Popen(["notepad.exe"])
    time.sleep(2)
    h = u.FindWindowW("Notepad", None)
    if h:
        force_foreground(h)
    time.sleep(1.0)

    pyw = str(ROOT / ".venv" / "Scripts" / "pythonw.exe")
    app = subprocess.Popen([pyw, str(ROOT / "run_dev.py"), "--smoke", "40"])
    app_ps = psutil.Process(app.pid)
    time.sleep(8)  # 模型載入＋orb show 穩定

    samples = []
    for _ in range(12):
        procs = [app_ps] + app_ps.children(recursive=True)
        for p in procs:
            try:
                p.cpu_percent(None)  # _reset baseline
            except psutil.Error:
                pass
        time.sleep(1.0)
        cur = 0.0
        for p in procs:
            try:
                cur += p.cpu_percent(None)
            except psutil.Error:
                pass
        samples.append(cur)

    procs = [app_ps] + app_ps.children(recursive=True)
    rss = sum(p.memory_info().rss for p in procs if p.is_running())
    ncpu = psutil.cpu_count() or 1
    mean_single = sum(samples) / len(samples)
    result = {
        "n_cores": ncpu,
        "cpu_percent_single_core_mean": round(mean_single, 1),
        "cpu_percent_max": round(max(samples), 1),
        "cpu_percent_of_all_cores_mean": round(mean_single / ncpu, 2),
        "ram_mb": round(rss / 1e6, 0),
        "procs": [(p.name(), round(p.memory_info().rss / 1e6)) for p in procs][:12],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    (ROOT / "docs" / "perf_results.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        np_proc.kill()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
