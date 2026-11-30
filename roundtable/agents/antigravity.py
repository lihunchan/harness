# -*- coding: utf-8 -*-
"""Gemini 席位：驱动 Google Antigravity CLI（agy）的无头模式，使用已登录的 Google 账号订阅。

Gemini CLI 已于 2026 年 6 月停止对个人订阅服务，agy 是 Google 官方的继任者。实测版本 1.5.20。

两个实测得到的要点：
1. 提示词通过标准输入以 JSON 行传入（--input-format stream-json），不受命令行长度限制。
2. 无头模式下，如果它想用一个需要人工批准的工具（比如终端命令），整轮会直接结束且没有任何输出。
   所以这里显式加一条「禁止终端命令」的规则——被规则拒绝时它只会收到一个工具错误，然后继续作答。
   万一仍然出现空输出，再自动追问一次，让它不用工具直接回答。
"""
import json
import os

from . import proc
from .base import Agent, short

SESSION_SETTINGS = {"permissions": {"deny": ["command(*)"]}}

NUDGE = ("你刚才想用的工具在这场圆桌里不可用，已被拒绝（这里不能执行终端命令，也不能做需要人工批准的操作）。"
         "请不要再调用它，直接基于你已经掌握的信息，给出你这一轮的完整发言。")

_LABEL_KEYS = ("query", "url", "path", "targetfile", "absolutepath", "commandline",
               "searchpath", "pattern", "directorypath")


def _describe_tool(name, params):
    name = str(name or "")
    params = params if isinstance(params, dict) else {}
    lowered = {str(k).lower(): v for k, v in params.items()}
    label = ""
    for key in _LABEL_KEYS:
        if lowered.get(key):
            label = str(lowered[key])
            break
    if name == "search_web":
        kind = "search"
    elif name.startswith("read_url") or "browser" in name:
        kind = "fetch"
    elif name in ("run_command", "send_command_input", "command_status"):
        kind = "command"
    elif name.startswith("write") or "replace" in name or name == "sed_file":
        kind = "write"
    elif name in ("view_file", "list_dir", "grep_search", "find_by_name", "read_file"):
        kind = "read"
    else:
        kind = "tool"
    if kind in ("read", "write") and "/" in label:
        label = label.rstrip("/").rsplit("/", 1)[-1]
    return kind, short(label or name)


class AgyParser(object):
    def __init__(self, emit):
        self.emit = emit
        self.session_id = None
        self.model = None
        self.error = None
        self.meta = {}
        self.denied = []
        self._final = None
        self._segment = ""
        self._last_segment = ""

    def final_text(self):
        if self._final is not None and self._final.strip():
            return self._final
        return self._segment or self._last_segment

    def feed(self, obj):
        if obj.get("conversation_id"):
            self.session_id = obj["conversation_id"]
        event = obj.get("event")
        if event == "init":
            model = (obj.get("init") or {}).get("model")
            if model:
                self.model = model
                self.emit({"type": "model", "model": model})
        elif event == "step_update":
            self._step(obj.get("step_update") or {})
        elif event == "result":
            self._result(obj.get("result") or {})

    def _end_segment(self):
        if self._segment.strip():
            self._last_segment = self._segment
            self.emit({"type": "segment_end"})
        self._segment = ""

    def _step(self, step):
        if step.get("conversation_id"):
            self.session_id = step["conversation_id"]
        stype = step.get("step_type")
        state = step.get("state")
        if stype == "agent_response":
            delta = step.get("text_delta")
            if delta:
                self._segment += delta
                self.emit({"type": "delta", "text": delta})
        elif stype == "tool":
            info = step.get("tool_info") or {}
            kind, label = _describe_tool(step.get("tool_name") or info.get("name"), info.get("parameters"))
            if state == "ACTIVE":
                self._end_segment()
            mapped = {"ACTIVE": "active", "DONE": "done", "ERROR": "error"}.get(state, "active")
            self.emit({"type": "activity", "id": "step-%s" % step.get("step_index"),
                       "kind": kind, "label": label, "state": mapped})

    def _result(self, result):
        if result.get("conversation_id"):
            self.session_id = result["conversation_id"]
        usage = result.get("usage") or {}
        self.meta["usage"] = {
            "input": (usage.get("input_tokens") or 0) + (usage.get("cache_read_tokens") or 0),
            "output": usage.get("output_tokens") or 0,
        }
        self.denied = result.get("denied_actions") or []
        status = result.get("status")
        if status and status != "SUCCESS":
            err = result.get("error")
            if isinstance(err, dict):
                err = err.get("message") or json.dumps(err, ensure_ascii=False)
            self.error = str(err or ("Antigravity CLI 返回状态 %s" % status))
        else:
            self._final = (result.get("response") or "").rstrip("\n")


class AntigravityAgent(Agent):
    key = "gemini"
    name = "Gemini"
    vendor = "Google"
    cli_label = "Antigravity CLI"
    binary = "agy"
    efforts = ()  # 推理强度已经包含在模型名里（…-low / -medium / -high / -xhigh）
    model_suggestions = ("gemini-4-neon-high", "gemini-4-carbon-high", "gemini-4-argon-high",
                         "gemini-4-hydrogen-high", "gemini-3.8-flash-high")

    def candidates(self):
        home = os.path.expanduser("~")
        return [
            os.path.join(home, ".local", "bin", "agy"),
            os.path.join(home, ".gemini", "antigravity-cli", "bin", "agy"),
        ]

    def env(self):
        if self.cfg.get("inherit_env"):
            return proc.child_env()
        return proc.child_env(drop_names=("GEMINI_API_KEY", "GOOGLE_API_KEY"))

    def tool_note(self):
        return ("你可以用 search_web 联网查资料，用文件工具读写共享工作区里的文件。"
                "终端命令（run_command）在这里被禁用，请不要调用。")

    def check(self):
        path = self.locate()
        if not path:
            return {"found": False,
                    "detail": "没有找到 agy 命令行（Google Antigravity CLI）。安装后会自动识别。"}
        env = self.env()
        _, out, _ = proc.quick([path, "--version"], env=env)
        version = (out.strip().split() or [""])[-1]
        # agy 没有单独的「登录状态」命令；能列出模型就说明登录有效
        code, out, err = proc.quick([path, "models"], env=env, timeout=40)
        models = []
        for line in out.splitlines():
            if "\t" in line:
                mid = line.split("\t", 1)[0].strip()
                if mid.startswith("gemini-"):
                    models.append(mid)
        logged_in = (code == 0 and bool(models))
        detail = "已登录（Google 账号）" if logged_in else \
            "尚未登录或无法获取模型列表：在终端运行一次 agy 完成登录。"
        status = {"found": True, "path": path, "version": version, "logged_in": logged_in,
                  "detail": detail}
        if models:
            status["models"] = models
        return status

    def build_argv(self, path, session_id, timeout):
        argv = [
            path,
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--mode", "accept-edits",                       # 工作区内的文件编辑自动通过
            "--settings", json.dumps(SESSION_SETTINGS),      # 仅本次有效，不会写入用户的设置
            "--print-timeout", "%ds" % int(timeout or 900),
        ]
        if self.model:
            argv += ["--model", self.model]
        if self.effort:
            argv += ["--effort", self.effort]
        if session_id:
            argv += ["--conversation", session_id]
        return argv

    @staticmethod
    def _stdin(prompt):
        return json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"

    def run_turn(self, prompt, session_id, cwd, emit, cancel, timeout):
        path = self.locate()
        parser = AgyParser(emit)
        if not path:
            parser.error = "没有找到 agy 命令行。"
            return self._finish(parser, proc.ProcResult(0, ""), timeout)
        res = self._run_cli(self.build_argv(path, session_id, timeout), self._stdin(prompt),
                            cwd, parser, cancel, timeout)
        stuck = (not res.cancelled and not res.timed_out and not res.spawn_error
                 and parser.error is None and not parser.final_text().strip()
                 and parser.denied and parser.session_id)
        if stuck:
            # 工具被拒导致整轮空输出：在同一个会话里追问一次
            emit({"type": "activity", "kind": "note", "state": "done",
                  "label": "它想用的工具被拒绝了，已提示它直接作答"})
            retry = AgyParser(emit)
            retry.model = parser.model
            res = self._run_cli(self.build_argv(path, parser.session_id, timeout), self._stdin(NUDGE),
                                cwd, retry, cancel, timeout)
            if not retry.session_id:
                retry.session_id = parser.session_id
            parser = retry
        return self._finish(parser, res, timeout)
