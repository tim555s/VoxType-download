# -*- mode: python ; coding: utf-8 -*-
# VoxType onedir 打包（Cython 加密版）：
# - pcinput 本身唔以 .py/.pyc 出貨：全部由 packaging/cython_ext.py 先編晒成
#   build/pyd/pcinput/*.pyd，再作為 binaries 放入 _internal\pcinput\（source 見唔到）
# - entry 係 packaging/entry.py 呢個 thin launcher（一行 import）
# - 模型（models/）唔塞入 exe，由 build.ps1 複製去 dist\VoxType\_internal\models

import glob
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, os.pardir))

from PyInstaller.utils.hooks import collect_all, collect_data_files

PYD_DIR = os.path.join(ROOT, "build", "pyd", "pcinput")
pyd_files = glob.glob(os.path.join(PYD_DIR, "*.pyd"))
assert pyd_files, "冇搵到 build/pyd/pcinput/*.pyd — 先跑 packaging/cython_ext.py"

datas = [
    (os.path.join(ROOT, "pcinput", "yue2sch_dict.json"), "pcinput"),
    (os.path.join(ROOT, "pcinput", "assets", "tray.png"), "pcinput/assets"),
]
datas += collect_data_files("opencc")

binaries, extra_datas, hiddenimports = collect_all("sherpa_onnx")
datas += extra_datas

# pcinput 排除咗，佢 runtime 先 import 嘅第三方要喺呢度補返
# （標準庫都要列：Cython .pyd 對 PyInstaller 靜態分析係opaque，pyd 入面
#   lazy import 嘅嘢全部睇唔到 → 全部要人手 hiddenimports）
hiddenimports += [
    "uiautomation",
    "comtypes",
    "comtypes.stream",
    "sounddevice",
    "opencc",
    "numpy",
    "PIL.Image",
    "PIL.ImageDraw",
    "PIL.ImageFont",
    "PIL.ImageGrab",
    "sherpa_onnx",
    "logging.handlers",
    "queue",
    "webbrowser",
    "winreg",
    "shutil",
    "dataclasses",
    "json",
    "math",
    "re",
    "unicodedata",
    "functools",
    "enum",
    "wave",
    "ctypes.wintypes",
    "pathlib",
    "threading",
]
binaries += [(f, "pcinput") for f in pyd_files]

a = Analysis(
    [os.path.join(ROOT, "packaging", "entry.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["torch", "matplotlib", "pandas", "scipy", "pytest",
              "tkinter", "pydoc_data", "setuptools", "pcinput",
              # 用戶 12:24「縮細程序」：Pillow AVIF plugin 7.5MB（我哋只用
              # PNG）—唔會再 drag 入 _avif.cp312 pyd
              "PIL.AvifImagePlugin", "PIL.MpegImagePlugin",
              "PIL.FpxImagePlugin", "PIL.MspImagePlugin"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="VoxType",
    debug=False,
    strip=False,
    upx=False,
    console=False,  # 冇黑色 window；日誌入 %APPDATA%\VoxType\VoxType.log
    icon=(os.path.join(ROOT, "pcinput", "assets", "pcinput.ico")
          if os.path.exists(os.path.join(ROOT, "pcinput", "assets", "pcinput.ico"))
          else None),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="VoxType",
)
