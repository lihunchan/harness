# -*- coding: utf-8 -*-
"""模拟模型：不调用任何真实服务，用来跑自动测试，以及用 --mock 预览界面。"""
import os
import re
import time
import uuid

from .base import Agent, TurnResult

FILE_RE = re.compile(r"`([^`\n]+\.md)`")


def _turn_block(prompt):
    # 开场说明里也提到了 <your_turn> 这个词，真正的指令块是最后一个
    start = prompt.rfind("<your_turn>")
    return prompt[start:] if start >= 0 else prompt


def demo_script(agent, prompt, turn_no):
    """--mock 模式下的台词：按环节给出像样的内容，方便看界面效果。"""
    block = _turn_block(prompt)
    if "[PASS]" in block and turn_no >= 3:
        return "[PASS]"
    target = FILE_RE.search(block)
    if target and ("写入" in block):
        return ("（模拟）我已把文档写入 `%s`。\n\n**结论摘要**\n\n1. 第一条结论\n2. 第二条结论\n\n"
                "| 方案 | 优点 | 风险 |\n| --- | --- | --- |\n| A | 简单 | 扩展性一般 |\n| B | 灵活 | 成本高 |"
                % target.group(1))
    if "独立" in block:
        return ("（模拟）我是 %s，这是我的独立方案：\n\n- **结论**：先做最小可行版本\n- **理由**：风险最低、反馈最快\n\n"
                "```python\nprint('hello roundtable')\n```" % agent.name)
    return ("（模拟）我是 %s。针对上面的内容，我的看法是：这个方向可行，但需要注意两点——"
            "其一是成本，其二是可维护性。@%s 你怎么看第二点？"
            % (agent.name, "GPT" if agent.key != "gpt" else "Claude"))


class MockAgent(Agent):
    cli_label = "模拟"
    binary = "true"

    def __init__(self, key, name, vendor="Mock", cfg=None, script=None, delay=0.03):
        super(MockAgent, self).__init__(cfg if cfg is not None else {"enabled": True})
        self.key = key
        self.name = name
        self.vendor = vendor
        self.script = script or demo_script
        self.delay = delay
        self.prompts = []       # 收到过的每一份提示词（测试用）
        self.sessions = []      # 每一轮传进来的会话 id（测试用）
        self.fail_resume = False
        self.write_files = True  # 被要求写文档时是否真的写（设为 False 可测试兜底逻辑）

    def check(self):
        return {"found": True, "path": "(mock)", "version": "mock", "logged_in": True,
                "detail": "模拟模型，不消耗任何额度"}

    def tool_note(self):
        return "（模拟模型没有真实工具。）"

    def run_turn(self, prompt, session_id, cwd, emit, cancel, timeout):
        self.prompts.append(prompt)
        self.sessions.append(session_id)
        if self.fail_resume and session_id:
            return TurnResult(error="mock：找不到这个会话")
        emit({"type": "model", "model": "mock-" + self.key})
        text = self.script(self, prompt, len(self.prompts))
        if isinstance(text, TurnResult):
            return text
        block = _turn_block(prompt)
        if self.delay and ("搜索" in block or "调研" in block):
            aid = "mock-" + uuid.uuid4().hex[:6]
            emit({"type": "delta", "text": "我先查一下资料。"})
            emit({"type": "segment_end"})
            emit({"type": "activity", "id": aid, "kind": "search", "label": "示例搜索词", "state": "active"})
            if cancel.wait(self.delay * 12):
                return TurnResult(cancelled=True, session_id=session_id)
            emit({"type": "activity", "id": aid, "state": "done"})
        target = FILE_RE.search(block)
        if self.write_files and target and "写入共享工作区的文件" in block and text != "[PASS]":
            path = os.path.join(cwd, target.group(1))
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("# 模拟文档\n\n由 %s 写入（模拟）。\n\n%s\n" % (self.name, text))
            emit({"type": "activity", "id": "mock-w" + uuid.uuid4().hex[:6], "kind": "write",
                  "label": target.group(1), "state": "done"})
        step = 6
        for i in range(0, len(text), step):
            if cancel.is_set():
                return TurnResult(cancelled=True, session_id=session_id)
            emit({"type": "delta", "text": text[i:i + step]})
            if self.delay:
                time.sleep(self.delay)
        sid = session_id or ("mock-%s-%s" % (self.key, uuid.uuid4().hex[:8]))
        return TurnResult(text=text, session_id=sid,
                          meta={"model": "mock-" + self.key,
                                "usage": {"input": len(prompt), "output": len(text)}})
