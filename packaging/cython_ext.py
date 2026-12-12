# -*- coding: utf-8 -*-
"""Cython 編譯 pcinput/*.py → build/pyd/pcinput/*.pyd。

出貨只擺 C 編譯出来嘅原生 .pyd（冇 .py／.pyc），其他人拆到 exe 都返返唔到
source（防解編譯）。用法（由 build.ps1 帶）：
    python packaging\\cython_ext.py build_ext -b build\\pyd
"""
import glob

from setuptools import setup
from Cython.Build import cythonize

srcs = [s.replace("\\", "/") for s in glob.glob("pcinput/*.py")]

setup(
    name="voxtype_ext",
    version="0.1.0",
    # 防反編譯主力＝C 編譯（pyd 還原返嚟係 C code，唔係 Python bytecode；
    # docstrings 抽取器喺 Cython 3.2 無得關—已實測 unknown directive，
    # 保留亦只係設計註解，邏輯結構照樣反唔到）
    ext_modules=cythonize(srcs, compiler_directives={"language_level": "3"},
                          quiet=True),
)
