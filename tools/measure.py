"""延遲＋CER 量度（终審口径版）：模拟目标机（4 核 CPU、冇 GPU），
T1/T2 計到「目標欄出現第一個字」為止（E2E，包含認字＋剪貼板注入＋UIA 覆核）。

定義（spec §5／G1）：
  T2_e2e = 聲學句尾（segment.end_s）→ 目標輸入位見到第一個字
  T1_e2e = VAD 落筆句尾決定（pop_segment 攞到手）→ 第一個字
以真實時間喂聲（32ms 一塊）。每句開新 Notepad，注入後 UIA 覆核文字變化。
CER 兩模式都量：written_mode=False（出貨預設，保留粵語字面）同 True（書面語）。
"""
from __future__ import annotations

import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.cer import cer  # noqa: E402

u = __import__("ctypes").windll.user32


def simulate_cores(n: int = 4) -> bool:
    import ctypes

    kernel32 = ctypes.windll.kernel32
    cur = ctypes.c_size_t()
    sysm = ctypes.c_size_t()
    if not kernel32.GetProcessAffinityMask(kernel32.GetCurrentProcess(), ctypes.byref(cur), ctypes.byref(sysm)):
        print("（注意）攞唔到 affinity mask（沙盒）→ 數字係全速機口径")
        return False
    mask = 0
    for b in range(64):
        if (cur.value >> b) & 1 and bin(mask).count("1") < n:
            mask |= 1 << b
    ok = kernel32.SetProcessAffinityMask(kernel32.GetCurrentProcess(), mask)
    print(f"affinity：現有={cur.value:#x} → 設={mask:#x} ({'成功' if ok else '失敗'})")
    return bool(ok)


def force_foreground(hwnd: int) -> None:
    k = __import__("ctypes").windll.kernel32
    fg = u.GetForegroundWindow()
    fg_tid = u.GetWindowThreadProcessId(fg, None)
    cur_tid = k.GetCurrentThreadId()
    u.keybd_event(0x12, 0, 0, 0)
    u.keybd_event(0x12, 0, 2, 0)
    u.AttachThreadInput(cur_tid, fg_tid, True)
    u.SetForegroundWindow(hwnd)
    u.AttachThreadInput(cur_tid, fg_tid, False)


def open_notepad():
    proc = subprocess.Popen(["notepad.exe"])
    deadline = time.time() + 8
    while time.time() < deadline:
        h = u.FindWindowW("Notepad", None)
        if h:
            force_foreground(h)
            time.sleep(1.0)
            return proc, h
        time.sleep(0.2)
    proc.kill()
    raise RuntimeError("notepad 開唔到")


def close_notepad(proc, hwnd) -> None:
    u.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def notepad_text():
    import uiautomation as auto

    win = auto.WindowControl(searchDepth=1, ClassName="Notepad")
    doc = win.DocumentControl(searchDepth=5) or win.EditControl(searchDepth=5)
    return doc.GetTextPattern().DocumentRange.GetText(-1)


def main() -> int:
    from pcinput.asr import load_sensevoice
    from pcinput.audio import open_wav
    from pcinput.inject import focused_edit_info, make_injector
    from pcinput.post import finalize
    from pcinput.vad import SentenceSegmenter

    simulate_cores(4)
    corpus = ROOT / "data" / "corpus"
    refs = {}
    for ln in (corpus / "reference.tsv").read_text(encoding="utf-8").splitlines():
        if ln.strip():
            f, t = ln.split("\t", 1)
            refs[f] = t

    rec = load_sensevoice(num_threads=4)
    injector = make_injector()
    rows = []

    for name, ref in refs.items():
        # E2E 注入目標：每句新 Notepad（乾淨對照）
        np_proc, np_hwnd = open_notepad()
        try:
            info = focused_edit_info()
            src = open_wav(corpus / name)
            seg_obj = SentenceSegmenter(end_silence_s=0.6)
            t0 = time.perf_counter()
            audio_len = 0.0
            found = None
            while True:
                chunk = src.read_chunk()
                if chunk is None:
                    break
                audio_len += len(chunk) / 16000.0
                seg_obj.feed(chunk)
                s = seg_obj.pop_segment()
                if s is not None:
                    found = (s, time.perf_counter())
                    break
                ahead = t0 + audio_len - time.perf_counter()
                if ahead > 0:
                    time.sleep(ahead)
            if found is None:
                print(f"{name}: VAD 冇切到句")
                continue
            s, t_pop = found
            r = rec.transcribe(s.samples)
            raw = r.text if hasattr(r, "text") else str(r)

            out_def = finalize(raw, written_mode=False)
            out_wr = finalize(raw, written_mode=True)

            # 真注入＋等第一個字喺 Notepad 出現
            res = injector.inject_text(out_wr, info)
            t_first = None
            deadline = time.perf_counter() + 3.0
            while time.perf_counter() < deadline:
                cur = notepad_text()
                if cur and cur.strip():
                    t_first = time.perf_counter()
                    break
                time.sleep(0.02)
            if t_first is None:
                print(f"{name}: 注入後唔見字（{res}）")
                continue
            t2e = t_first - (t0 + s.end_s)
            t1e = t_first - t_pop
            c_def = cer(ref, out_def)
            c_wr = cer(ref, out_wr)
            rows.append({
                "file": name, "ref": ref,
                "out_default": out_def, "out_written": out_wr,
                "cer_default": c_def, "cer_written": c_wr,
                "t1_e2e": t1e, "t2_e2e": t2e, "inject": str(res),
            })
            print(f"{name}: T1e={t1e:.2f}s T2e={t2e:.2f}s "
                  f"CER(預設)={c_def:.2%} CER(書面)={c_wr:.2%} ref={ref!r} 預設={out_def!r}")
        finally:
            close_notepad(np_proc, np_hwnd)

    def m(xs):
        return (statistics.mean(xs), max(xs)) if xs else (0.0, 0.0)

    t1s = [r["t1_e2e"] for r in rows]
    t2s = [r["t2_e2e"] for r in rows]
    cd = [r["cer_default"] for r in rows]
    cw = [r["cer_written"] for r in rows]
    stats = {
        "n": len(rows),
        "T1_e2e_mean": m(t1s)[0], "T1_e2e_max": m(t1s)[1],
        "T2_e2e_mean": m(t2s)[0], "T2_e2e_max": m(t2s)[1],
        "CER_default_mean": m(cd)[0], "CER_default_max": m(cd)[1],
        "CER_written_mean": m(cw)[0], "CER_written_max": m(cw)[1],
    }
    print("\n== 總結 ==", stats)

    import json

    (ROOT / "docs" / "measure_results.json").write_text(
        json.dumps({"stats": stats, "rows": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
