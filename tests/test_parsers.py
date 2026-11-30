# -*- coding: utf-8 -*-
"""三家命令行事件流的解析测试。

fixtures/ 里是 2026-11-30 在本机实际录下来的输出（脱敏、裁剪过），
所以这些测试验证的是「真实的输出格式能被正确解析」。
"""
import json
import os
import unittest

from roundtable.agents.antigravity import AgyParser
from roundtable.agents.claude import ClaudeParser
from roundtable.agents.codex import CodexParser, _short_command

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def replay(parser_cls, name):
    events = []
    parser = parser_cls(events.append)
    with open(os.path.join(FIXTURES, name), "r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                parser.feed(json.loads(line))
    return parser, events


def segments(events):
    """把增量文字按 segment_end 切成段。"""
    out, current = [], ""
    for ev in events:
        if ev["type"] == "delta":
            current += ev["text"]
        elif ev["type"] == "segment_end":
            out.append(current)
            current = ""
    out.append(current)
    return out


def activities(events):
    """按 id 合并活动事件，得到每个活动的最终状态。"""
    merged = {}
    order = []
    for ev in events:
        if ev["type"] != "activity":
            continue
        aid = ev.get("id")
        if aid not in merged:
            merged[aid] = {}
            order.append(aid)
        for field in ("kind", "label", "state"):
            if ev.get(field):
                merged[aid][field] = ev[field]
    return [merged[aid] for aid in order]


class ClaudeParserTest(unittest.TestCase):
    def test_search_then_write_then_answer(self):
        parser, events = replay(ClaudeParser, "claude_search_write.jsonl")
        self.assertIsNone(parser.error)
        self.assertEqual(parser.session_id, "11111111-1111-4111-8111-111111111111")
        self.assertEqual(parser.model, "claude-fable-5-2")
        self.assertTrue(parser.final_text().startswith("Python 3.14.0 was released on October 7, 2025."))

        parts = segments(events)
        # 第一段是它去搜索之前说的话，最后一段才是正式发言
        self.assertEqual(parts[0], "The word was: pong")
        self.assertEqual(parts[-1], parser.final_text())

        acts = activities(events)
        self.assertEqual([a["kind"] for a in acts], ["search", "write"])
        self.assertEqual(acts[0]["label"], "Python 3.14.0 release date")
        self.assertEqual(acts[1]["label"], "note-claude.md")
        self.assertTrue(all(a["state"] == "done" for a in acts))

        self.assertEqual(parser.meta["rate_limit"], {"five_hour": 0.25, "seven_day": 0.5})
        self.assertGreater(parser.meta["usage"]["output"], 0)

    def test_text_is_not_duplicated_by_assistant_events(self):
        # 增量事件和随后的完整 assistant 事件带的是同一段文字，不能算两遍
        _, events = replay(ClaudeParser, "claude_search_write.jsonl")
        streamed = "".join(ev["text"] for ev in events if ev["type"] == "delta")
        self.assertEqual(streamed.count("The word was: pong"), 1)

    def test_error_result(self):
        events = []
        parser = ClaudeParser(events.append)
        parser.feed({"type": "result", "subtype": "success", "is_error": True,
                     "result": "Not logged in · Please run /login", "session_id": "s"})
        self.assertEqual(parser.error, "Not logged in · Please run /login")

    def test_without_partial_messages(self):
        events = []
        parser = ClaudeParser(events.append)
        parser.feed({"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "你好"}]}})
        self.assertEqual(parser.final_text(), "你好")


class CodexParserTest(unittest.TestCase):
    def test_resume_with_web_search(self):
        parser, events = replay(CodexParser, "codex_search.jsonl")
        self.assertIsNone(parser.error)
        self.assertEqual(parser.session_id, "22222222-2222-4222-8222-222222222222")
        self.assertIn("October 7, 2025", parser.final_text())
        parts = segments(events)
        self.assertEqual(len(parts), 2)             # 「我去查一下」+ 正式回答
        self.assertEqual(parts[-1], parser.final_text())
        acts = activities(events)
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0]["kind"], "search")
        self.assertIn("Python 3.14.0", acts[0]["label"])
        self.assertEqual(acts[0]["state"], "done")

    def test_command_execution(self):
        parser, events = replay(CodexParser, "codex_command.jsonl")
        acts = activities(events)
        self.assertEqual(acts[0]["kind"], "command")
        self.assertEqual(acts[0]["state"], "done")
        self.assertTrue(acts[0]["label"].startswith("python3 - <<'PY'"))
        self.assertTrue(parser.final_text())

    def test_turn_failed(self):
        parser = CodexParser(lambda ev: None)
        parser.feed({"type": "error", "message": "usage limit reached"})
        parser.feed({"type": "turn.failed", "error": {"message": "usage limit reached"}})
        self.assertEqual(parser.error, "usage limit reached")

    def test_short_command_strips_shell_wrapper(self):
        self.assertEqual(_short_command('/bin/zsh -lc "ls -la"'), "ls -la")
        self.assertEqual(_short_command("cat notes.md"), "cat notes.md")


class AgyParserTest(unittest.TestCase):
    def test_resume_with_web_search(self):
        parser, events = replay(AgyParser, "agy_search.jsonl")
        self.assertIsNone(parser.error)
        self.assertEqual(parser.session_id, "33333333-3333-4333-8333-333333333333")
        self.assertIn("October 7, 2025", parser.final_text())
        streamed = "".join(ev["text"] for ev in events if ev["type"] == "delta")
        self.assertEqual(streamed.rstrip("\n"), parser.final_text())
        acts = activities(events)
        self.assertEqual(acts, [{"kind": "search", "label": "Python 3.14.0 release date", "state": "done"}])

    def test_denied_tool_leaves_empty_response(self):
        # 无头模式下工具需要人工批准时：整轮没有输出，denied_actions 里说明了原因
        parser, events = replay(AgyParser, "agy_denied.jsonl")
        self.assertIsNone(parser.error)
        self.assertEqual(parser.final_text(), "")
        self.assertEqual(parser.denied[0]["action"], "command")
        acts = activities(events)
        self.assertEqual([(a["kind"], a["state"]) for a in acts], [("write", "done"), ("command", "error")])
        self.assertEqual(acts[0]["label"], "note-gemini.md")

    def test_deny_rule_lets_it_continue(self):
        # 加了显式的禁止规则后：命令报错，但它会继续把话说完
        parser, events = replay(AgyParser, "agy_deny_rule.jsonl")
        self.assertIn("FINISHED", parser.final_text())
        acts = activities(events)
        self.assertEqual((acts[-1]["kind"], acts[-1]["state"]), ("command", "error"))

    def test_error_status(self):
        parser = AgyParser(lambda ev: None)
        parser.feed({"event": "result", "result": {"status": "ERROR", "error": {"message": "quota exceeded"}}})
        self.assertEqual(parser.error, "quota exceeded")


if __name__ == "__main__":
    unittest.main()
