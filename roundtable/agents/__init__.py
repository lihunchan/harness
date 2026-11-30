# -*- coding: utf-8 -*-
"""三个席位各自的适配器。"""
from collections import OrderedDict

from .antigravity import AntigravityAgent
from .claude import ClaudeAgent
from .codex import CodexAgent
from .mock import MockAgent


def build_agents(cfg, mock=False):
    agents_cfg = cfg["agents"]
    if mock:
        return OrderedDict([
            ("claude", MockAgent("claude", "Claude", "Anthropic", agents_cfg["claude"])),
            ("gpt", MockAgent("gpt", "GPT", "OpenAI", agents_cfg["gpt"])),
            ("gemini", MockAgent("gemini", "Gemini", "Google", agents_cfg["gemini"])),
        ])
    return OrderedDict([
        ("claude", ClaudeAgent(agents_cfg["claude"])),
        ("gpt", CodexAgent(agents_cfg["gpt"])),
        ("gemini", AntigravityAgent(agents_cfg["gemini"])),
    ])
