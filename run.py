#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""启动圆桌。

    python3 run.py            正常启动（使用本机已登录的三家命令行）
    python3 run.py --mock     模拟模式（不调用真实模型，只看界面）

从任何目录运行都可以；等价于在本目录下执行 python3 -m roundtable。
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from roundtable.__main__ import main  # noqa: E402

if __name__ == "__main__":
    main()
