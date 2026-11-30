#!/bin/zsh
# 双击启动圆桌。关闭这个终端窗口（或按 Ctrl+C）即可退出。
cd "$(dirname "$0")" || exit 1
exec /usr/bin/env python3 run.py "$@"
