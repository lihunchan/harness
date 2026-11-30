# -*- coding: utf-8 -*-
"""模型适配器的公共部分。

每个适配器把一家官方命令行（无头模式）包装成同一个接口：

    run_turn(prompt, session_id, cwd, emit, cancel, timeout) -> TurnResult

运行过程中通过 emit(dict) 上报进度，事件有：
    {"type": "delta", "text": "..."}        正在生成的文字（追加到当前这段）
    {"type": "segment_end"}                 当前这段文字结束（后面要去调用工具了）
    {"type": "activity", "id", "kind", "label", "state"}   一次工具调用（搜索、读写文件…）
    {"type": "model", "model": "..."}       本轮实际使用的模型

一轮结束后，以命令行给出的「最终回复」作为这位模型在圆桌上的发言。
"""
import json
import os
import re
import shutil
import threading

from . import proc


def short(text, limit=90):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


class TurnResult(object):
    def __init__(self, text="", session_id=None, error=None, cancelled=False, meta=None):
        self.text = text or ""
        self.session_id = session_id
        self.error = error
        self.cancelled = cancelled
        self.meta = meta or {}


class Agent(object):
    key = ""          # 席位：claude / gpt / gemini
    name = ""         # 圆桌上的名字
    vendor = ""       # 模型厂商
    cli_label = ""    # 背后的命令行产品名
    binary = ""       # 可执行文件名
    efforts = ()      # 可选的推理强度
    model_suggestions = ()

    def __init__(self, cfg):
        self.cfg = cfg
        self.seen_model = ""
        self._status = None
        self._status_lock = threading.Lock()

    # ------------------------------------------------------------ 配置
    @property
    def enabled(self):
        return bool(self.cfg.get("enabled", True))

    @property
    def model(self):
        return (self.cfg.get("model") or "").strip()

    @property
    def effort(self):
        return (self.cfg.get("effort") or "").strip()

    # ------------------------------------------------------------ 查找命令行
    def candidates(self):
        return []

    def locate(self):
        explicit = (self.cfg.get("path") or "").strip()
        if explicit:
            explicit = os.path.expanduser(explicit)
            return explicit if os.access(explicit, os.X_OK) else None
        found = shutil.which(self.binary, path=proc.search_path())
        if found:
            return found
        for candidate in self.candidates():
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    # ------------------------------------------------------------ 状态
    def check(self):
        raise NotImplementedError

    def status(self, refresh=False):
        with self._status_lock:
            if self._status is None or refresh:
                try:
                    status = self.check()
                except Exception as exc:
                    status = {"found": False, "detail": "检查时出错：%s" % exc}
                status["ready"] = bool(status.get("found") and status.get("logged_in"))
                self._status = status
            return self._status

    def cached_status(self):
        return self._status

    def describe(self):
        status = self._status
        models = list((status or {}).get("models") or self.model_suggestions)
        return {
            "key": self.key,
            "name": self.name,
            "vendor": self.vendor,
            "cli": self.cli_label,
            "enabled": self.enabled,
            "model": self.model,
            "effort": self.effort,
            "seen_model": self.seen_model,
            "efforts": list(self.efforts),
            "models": models,
            "status": status if status is not None else {"checking": True},
        }

    # ------------------------------------------------------------ 运行
    def tool_note(self):
        """写进开场说明里的一句话：这个模型在这里能用哪些工具。"""
        return ""

    def env(self):
        return proc.child_env()

    def run_turn(self, prompt, session_id, cwd, emit, cancel, timeout):
        raise NotImplementedError

    def _run_cli(self, argv, stdin_text, cwd, parser, cancel, timeout):
        def on_line(line):
            try:
                obj = json.loads(line)
            except ValueError:
                return
            if isinstance(obj, dict):
                parser.feed(obj)

        return proc.run_process(argv, stdin_text, cwd, self.env(), on_line, cancel, timeout)

    def _finish(self, parser, res, timeout):
        meta = dict(parser.meta)
        if parser.model:
            meta["model"] = parser.model
            self.seen_model = parser.model
        sid = parser.session_id
        if res.spawn_error:
            return TurnResult(error="无法启动 %s：%s" % (self.cli_label, res.spawn_error), meta=meta)
        if res.cancelled:
            return TurnResult(cancelled=True, session_id=sid, meta=meta)
        if res.timed_out:
            return TurnResult(error="超过 %d 秒仍未完成，已中止这一轮。" % int(timeout or 0),
                              session_id=sid, meta=meta)
        if parser.error:
            return TurnResult(error=short(parser.error, 600), session_id=sid, meta=meta)
        text = parser.final_text()
        if not text.strip():
            detail = res.stderr_tail()
            if res.returncode != 0:
                msg = detail or ("%s 异常退出（退出码 %s）" % (self.cli_label, res.returncode))
            else:
                msg = "这一轮没有产生任何输出。" + (("\n" + detail) if detail else "")
            return TurnResult(error=msg, session_id=sid, meta=meta)
        return TurnResult(text=text, session_id=sid, meta=meta)
