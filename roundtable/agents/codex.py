# -*- coding: utf-8 -*-
"""GPT 席位：驱动 Codex CLI 的非交互模式（codex exec --json），使用已登录的 ChatGPT 订阅。

实测版本 0.171.0（ChatGPT 桌面应用自带）。它的事件流里没有逐字增量，每条回复整段到达。
"""
import os
import re

from . import proc
from .base import Agent, short

SHELL_WRAPPER = re.compile(r"^/bin/(?:zsh|bash|sh)\s+-l?c\s+(.*)$", re.S)


def _short_command(command):
    command = str(command or "")
    found = SHELL_WRAPPER.match(command)
    if found:
        command = found.group(1).strip()
        if len(command) >= 2 and command[0] == command[-1] and command[0] in "\"'":
            command = command[1:-1]
    first = (command.strip().splitlines() or [""])[0]
    return short(first, 80)


def _read_toml_defaults(path):
    """只读取 config.toml 顶层的 model / model_reasoning_effort 两项，用来在界面上显示默认值。"""
    out = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if stripped.startswith("["):
                    break  # 进入小节了，顶层键到此为止
                found = re.match(r'^(model|model_reasoning_effort)\s*=\s*"([^"]*)"', stripped)
                if found:
                    out[found.group(1)] = found.group(2)
    except OSError:
        pass
    return out


class CodexParser(object):
    def __init__(self, emit):
        self.emit = emit
        self.session_id = None
        self.model = None
        self.error = None
        self.meta = {}
        self._final = ""
        self._open_text = False     # 有一段文字还显示在正文里、尚未收进「过程」
        self._last_error = None

    def final_text(self):
        return self._final

    def _close_text(self):
        # 它说完一句话接着去用工具（或又说了下一句）：前一句归入过程，保持时间顺序
        if self._open_text:
            self.emit({"type": "segment_end"})
            self._open_text = False

    def feed(self, obj):
        kind = obj.get("type")
        if kind == "thread.started":
            self.session_id = obj.get("thread_id") or self.session_id
        elif kind in ("item.started", "item.updated", "item.completed"):
            self._item(kind, obj.get("item") or {})
        elif kind == "turn.completed":
            usage = obj.get("usage") or {}
            self.meta["usage"] = {
                "input": usage.get("input_tokens") or 0,
                "output": (usage.get("output_tokens") or 0),
            }
        elif kind == "turn.failed":
            self.error = (obj.get("error") or {}).get("message") or self._last_error or "这一轮执行失败。"
        elif kind == "error":
            # 可能只是「正在重连」之类的提示；只有整轮失败时才当作错误报出来
            self._last_error = obj.get("message") or self._last_error

    def _item(self, event, item):
        itype = item.get("type")
        iid = item.get("id")
        done = event == "item.completed"
        if itype == "agent_message":
            if done and item.get("text"):
                self._close_text()
                self._open_text = True
                self._final = item["text"]
                self.emit({"type": "delta", "text": item["text"]})
            return
        if itype in ("web_search", "command_execution", "file_change", "mcp_tool_call"):
            self._close_text()
        if itype == "reasoning":
            if done and item.get("text"):
                label = short(re.sub(r"[*_`#]", "", item["text"]), 100)
                self.emit({"type": "activity", "id": iid, "kind": "think", "label": label, "state": "done"})
        elif itype == "web_search":
            action = item.get("action") or {}
            query = item.get("query") or action.get("query") or action.get("url") or ""
            kind = "fetch" if action.get("type") in ("open_page", "find_in_page") else "search"
            self.emit({"type": "activity", "id": iid, "kind": kind,
                       "label": short(query) if query else "联网搜索",
                       "state": "done" if done else "active"})
        elif itype == "command_execution":
            state = "active"
            if done:
                failed = item.get("status") in ("failed", "declined") or item.get("exit_code") not in (0, None)
                state = "error" if failed else "done"
            self.emit({"type": "activity", "id": iid, "kind": "command",
                       "label": _short_command(item.get("command")), "state": state})
        elif itype == "file_change":
            names = [os.path.basename(str(c.get("path") or "")) for c in item.get("changes") or []
                     if isinstance(c, dict)]
            self.emit({"type": "activity", "id": iid, "kind": "write",
                       "label": short("、".join(n for n in names if n) or "修改文件"),
                       "state": ("error" if item.get("status") == "failed" else "done") if done else "active"})
        elif itype == "mcp_tool_call":
            self.emit({"type": "activity", "id": iid, "kind": "tool",
                       "label": short("%s/%s" % (item.get("server"), item.get("tool"))),
                       "state": "done" if done else "active"})
        elif itype == "error":
            self._last_error = item.get("message") or self._last_error


class CodexAgent(Agent):
    key = "gpt"
    name = "GPT"
    vendor = "OpenAI"
    cli_label = "Codex CLI"
    binary = "codex"
    efforts = ("low", "medium", "high", "xhigh", "max")
    model_suggestions = ("gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-luna")

    def candidates(self):
        home = os.path.expanduser("~")
        return [
            os.path.join(home, ".local", "bin", "codex"),
            # ChatGPT 桌面应用自带一份 Codex CLI
            "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
            os.path.join(home, "Applications", "ChatGPT.app", "Contents", "Resources",
                         "codex-cli", "bin", "codex"),
            "/Applications/Codex.app/Contents/Resources/codex",
        ]

    def env(self):
        if self.cfg.get("inherit_env"):
            return proc.child_env()
        # 只走 ChatGPT 订阅登录，不让环境里的 API Key 把它切成按量计费
        return proc.child_env(drop_names=("CODEX_API_KEY", "OPENAI_API_KEY"))

    def tool_note(self):
        return ("你可以联网搜索查资料，可以在共享工作区里读写文件（写入被沙箱限制在工作区内）。"
                "除了读写工作区文件，不要运行其他终端命令。")

    def check(self):
        path = self.locate()
        if not path:
            return {"found": False,
                    "detail": "没有找到 codex 命令行。安装 ChatGPT 桌面应用或 Codex CLI 后会自动识别。"}
        env = self.env()
        _, out, _ = proc.quick([path, "--version"], env=env)
        version = (out.strip().split() or [""])[-1]
        code, out, err = proc.quick([path, "login", "status"], env=env)
        logged_in = (code == 0)
        said = (out + err).strip().splitlines()
        detail = ("已登录（ChatGPT 订阅）" if "chatgpt" in (out + err).lower() else "已登录") if logged_in else \
            "尚未登录：打开 ChatGPT 桌面应用登录一次，或在终端运行「下面这个路径 + login」。" + \
            ((" " + said[-1]) if said else "")
        home = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
        defaults = _read_toml_defaults(os.path.join(home, "config.toml"))
        return {"found": True, "path": path, "version": version, "logged_in": logged_in,
                "detail": detail,
                "default_model": defaults.get("model", ""),
                "default_effort": defaults.get("model_reasoning_effort", "")}

    def build_argv(self, path, session_id):
        argv = [
            path, "exec", "--json", "--color", "never",
            "--skip-git-repo-check",
            "-s", "workspace-write",              # 只允许写工作区，沙箱内命令不联网
            "-c", 'approval_policy="never"',      # 无人值守：需要审批的操作直接失败而不是挂住
            "-c", 'web_search="live"',            # 打开联网搜索
        ]
        if self.model:
            argv += ["-m", self.model]
        if self.effort:
            argv += ["-c", 'model_reasoning_effort="%s"' % self.effort]
        if session_id:
            argv += ["resume", session_id, "-"]   # "-" 表示提示词从标准输入读
        else:
            argv += ["-"]
        return argv

    def run_turn(self, prompt, session_id, cwd, emit, cancel, timeout):
        path = self.locate()
        parser = CodexParser(emit)
        if not path:
            parser.error = "没有找到 codex 命令行。"
            return self._finish(parser, proc.ProcResult(0, ""), timeout)
        shown = self.model or (self.cached_status() or {}).get("default_model")
        if shown:
            parser.model = shown
            emit({"type": "model", "model": shown})
        res = self._run_cli(self.build_argv(path, session_id), prompt, cwd, parser, cancel, timeout)
        if parser.error is None and not parser.final_text() and parser._last_error:
            parser.error = parser._last_error
        return self._finish(parser, res, timeout)
