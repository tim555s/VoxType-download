# -*- coding: utf-8 -*-
"""PyInstaller 入口（thin launcher）：真正程式碼全部係 C 編譯 .pyd。"""
import sys

from pcinput.main import main

sys.exit(main())
