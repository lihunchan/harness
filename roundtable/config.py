# -*- coding: utf-8 -*-
"""配置：内置默认值，叠加项目根目录下可选的 config.json。"""
import copy
import json
import os
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
DATA_DIR = os.path.join(ROOT, "data")
WORKSPACE_DIR = os.path.join(ROOT, "workspace")

# 三个席位的固定顺序（也是默认发言顺序）
AGENT_ORDER = ["claude", "gpt", "gemini"]

DEFAULTS = {
    "port": 8765,
    # 单个模型一轮发言的最长等待时间（秒）。调研时一轮可能要搜很多次，给得宽一些。
    "turn_timeout_seconds": 900,
    # 自由讨论默认最多几轮
    "max_rounds": 3,
    "agents": {
        # path 留空 = 自动查找；model / effort 留空 = 跟随该命令行自己的默认设置
        "claude": {"enabled": True, "path": "", "model": "", "effort": ""},
        "gpt": {"enabled": True, "path": "", "model": "", "effort": ""},
        # agy 里还能选到别家的模型，所以这里显式指定一个 Gemini 模型，保证这个席位确实是 Gemini
        "gemini": {"enabled": True, "path": "", "model": "gemini-4-neon-high", "effort": ""},
    },
}

_save_lock = threading.Lock()


def _merge(base, extra):
    out = copy.deepcopy(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load(path=CONFIG_PATH):
    data = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (ValueError, OSError) as exc:
            print("[config] 无法读取 %s：%s（改用默认配置）" % (path, exc))
    return _merge(DEFAULTS, data)


def save(cfg, path=CONFIG_PATH):
    with _save_lock:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
