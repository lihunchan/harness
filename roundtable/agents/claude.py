# -*- coding: utf-8 -*-
"""Claude 席位：驱动 Claude Code 的无头模式（claude -p），使用已登录的 Claude 订阅。

实测版本 2.1.330。事件流是 `--output-format stream-json --verbose --include-partial-messages`。
"""
import glob
import json
import os
import re

from . import proc
from .base import Agent, short

# 只给它讨论/调研/写文档用得上的工具；不给终端命令和子代理
BUILTIN_TOOLS = "WebSearch,WebFetch,Read,Write,Edit,Glob,Grep"
# 联网工具预先批准；读写文件由 acceptEdits 模式限定在工作目录内
AUTO_APPROVED = "WebSearch,WebFetch"


def _version_key(path):
    found = re.search(r"claude-code/(\d+(?:\.\d+)*)", path)
    return tuple(int(x) for x in found.group(1).split(".")) if found else ()


def _describe_tool(name, args):
    args = args if isinstance(args, dict) else {}
    if name == "WebSearch":
        return "search", short(args.get("query") or "联网搜索")
    if name == "WebFetch":
        return "fetch", short(args.get("url") or "读取网页")
    if name in ("Read", "Glob", "Grep"):
        target = args.get("file_path") or args.get("pattern") or args.get("path") or name
        return "read", short(os.path.basename(str(target)) or target)
    if name in ("Write", "Edit"):
        return "write", short(os.path.basename(str(args.get("file_path") or "")) or name)
    return "tool", short(name)


class ClaudeParser(object):
    def __init__(self, emit):
        self.emit = emit
        self.session_id = None
        self.model = None
        self.error = None
        self.meta = {}
        self._final = None
        self._streamed = set()   # 已经通过增量事件送出过文字的消息 id
        self._segment = ""       # 正在生成的这段文字
        self._last_segment = ""  # 上一段完整文字（没有 result 时用它兜底）

    def final_text(self):
        if self._final is not None:
            return self._final
        return self._segment or self._last_segment

    # ------------------------------------------------------------ 入口
    def feed(self, obj):
        if obj.get("parent_tool_use_id"):
            return  # 子代理内部的消息，不属于这位模型在圆桌上的发言
        kind = obj.get("type")
        if kind == "system":
            if obj.get("subtype") == "init":
                self.session_id = obj.get("session_id") or self.session_id
                if obj.get("model"):
                    self.model = obj["model"]
                    self.emit({"type": "model", "model": self.model})
        elif kind == "stream_event":
            self._stream(obj.get("event") or {})
        elif kind == "assistant":
            self._assistant(obj.get("message") or {})
        elif kind == "user":
            self._tool_results(obj.get("message") or {})
        elif kind == "rate_limit_event":
            self._rate_limit(obj.get("rate_limit_info") or {})
        elif kind == "result":
            self._result(obj)

    # ------------------------------------------------------------ 细节
    def _end_segment(self):
        if self._segment.strip():
            self._last_segment = self._segment
            self.emit({"type": "segment_end"})
        self._segment = ""

    def _stream(self, event):
        etype = event.get("type")
        if etype == "message_start":
            mid = (event.get("message") or {}).get("id")
            if mid:
                self._streamed.add(mid)
        elif etype == "content_block_start":
            block = event.get("content_block") or {}
            if block.get("type") in ("tool_use", "server_tool_use"):
                self._end_segment()
        elif etype == "content_block_delta":
            delta = event.get("delta") or {}
            if delta.get("type") == "text_delta" and delta.get("text"):
                self._segment += delta["text"]
                self.emit({"type": "delta", "text": delta["text"]})

    def _assistant(self, message):
        streamed = message.get("id") in self._streamed
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text" and not streamed and block.get("text"):
                # 没开增量输出时，整段文字在这里一次到达
                self._segment += block["text"]
                self.emit({"type": "delta", "text": block["text"]})
            elif btype in ("tool_use", "server_tool_use"):
                self._end_segment()
                kind, label = _describe_tool(block.get("name") or "", block.get("input"))
                self.emit({"type": "activity", "id": block.get("id"), "kind": kind,
                           "label": label, "state": "active"})

    def _tool_results(self, message):
        content = message.get("content")
        if not isinstance(content, list):
            return
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                self.emit({"type": "activity", "id": block.get("tool_use_id"),
                           "state": "error" if block.get("is_error") else "done"})

    def _rate_limit(self, info):
        windows = info.get("unifiedWindows") or {}
        limits = {}
        for name in ("five_hour", "seven_day"):
            util = (windows.get(name) or {}).get("utilization")
            if isinstance(util, (int, float)):
                limits[name] = util
        if limits:
            self.meta["rate_limit"] = limits

    def _result(self, obj):
        self.session_id = obj.get("session_id") or self.session_id
        usage = obj.get("usage") or {}
        self.meta["usage"] = {
            "input": (usage.get("input_tokens") or 0)
            + (usage.get("cache_read_input_tokens") or 0)
            + (usage.get("cache_creation_input_tokens") or 0),
            "output": usage.get("output_tokens") or 0,
        }
        if obj.get("is_error") or obj.get("subtype") not in (None, "success"):
            detail = obj.get("result") or "；".join(obj.get("errors") or []) or obj.get("subtype")
            self.error = str(detail or "Claude Code 报告了错误")
        else:
            self._final = obj.get("result") or ""


class ClaudeAgent(Agent):
    key = "claude"
    name = "Claude"
    vendor = "Anthropic"
    cli_label = "Claude Code"
    binary = "claude"
    efforts = ("low", "medium", "high", "xhigh", "max")
    model_suggestions = ("fable", "opus", "sonnet", "haiku")

    def candidates(self):
        home = os.path.expanduser("~")
        fixed = [
            os.path.join(home, ".local", "bin", "claude"),
            os.path.join(home, ".claude", "local", "claude"),
        ]
        # Claude 桌面应用自带一份 Claude Code，装在按版本号命名的目录里；取版本最高的
        root = os.path.join(home, "Library", "Application Support", "Claude", "claude-code")
        bundled = glob.glob(os.path.join(root, "*", "*", "claude.app", "Contents", "MacOS", "claude"))
        bundled += glob.glob(os.path.join(root, "*", "claude"))
        bundled.sort(key=_version_key, reverse=True)
        return fixed + bundled

    def env(self):
        if self.cfg.get("inherit_env"):
            return proc.child_env()
        # 去掉宿主（比如从 Claude 桌面应用里启动本服务时）留下的变量，以及 API Key：
        # 这个席位只走订阅登录，不希望悄悄变成按量计费。
        return proc.child_env(drop_prefixes=("CLAUDE", "ANTHROPIC_"), keep=("CLAUDE_CONFIG_DIR",))

    def tool_note(self):
        return ("你可以用 WebSearch / WebFetch 联网查资料，用 Read / Write / Edit 读写共享工作区里的文件。"
                "这里没有终端命令可用。")

    def check(self):
        path = self.locate()
        if not path:
            return {"found": False,
                    "detail": "没有找到 claude 命令行。安装 Claude 桌面应用或 Claude Code 后会自动识别。"}
        env = self.env()
        _, out, _ = proc.quick([path, "--version"], env=env)
        version = (out.strip().split() or [""])[0]
        code, out, err = proc.quick([path, "auth", "status"], env=env)
        logged_in, plan = (code == 0), ""
        try:
            info = json.loads(out)
            logged_in = bool(info.get("loggedIn"))
            plan = str(info.get("subscriptionType") or "")
        except ValueError:
            pass
        detail = ("已登录" + ("（%s 订阅）" % plan.capitalize() if plan else "")) if logged_in else \
            "尚未登录：打开 Claude 桌面应用登录一次；如果单独装了 Claude Code，在终端运行 claude 后输入 /login。"
        return {"found": True, "path": path, "version": version, "logged_in": logged_in,
                "plan": plan, "detail": detail}

    def build_argv(self, path, session_id):
        argv = [
            path, "-p",
            "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            "--tools", BUILTIN_TOOLS,
            "--allowedTools", AUTO_APPROVED,
            "--permission-mode", "acceptEdits",
            "--strict-mcp-config",
            "--disable-slash-commands",
        ]
        if self.model:
            argv += ["--model", self.model]
        if self.effort:
            argv += ["--effort", self.effort]
        if session_id:
            argv += ["--resume", session_id]
        return argv

    def run_turn(self, prompt, session_id, cwd, emit, cancel, timeout):
        path = self.locate()
        parser = ClaudeParser(emit)
        if not path:
            parser.error = "没有找到 claude 命令行。"
            return self._finish(parser, proc.ProcResult(0, ""), timeout)
        res = self._run_cli(self.build_argv(path, session_id), prompt, cwd, parser, cancel, timeout)
        return self._finish(parser, res, timeout)
