# -*- coding: utf-8 -*-
"""编排引擎和 HTTP 服务的测试。全部使用模拟模型，不调用任何真实服务。"""
import http.client
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest

from roundtable import config
from roundtable.agents.base import TurnResult
from roundtable.orchestrator import clean_reply, is_pass, parse_mentions, requested_mentions
from roundtable.server import App, make_server


def turn_block(prompt):
    # 开场说明里也提到了 <your_turn> 这个词，真正的指令块是最后一个
    start = prompt.rfind("<your_turn>")
    return prompt[start:] if start >= 0 else ""


def phase_of(prompt):
    found = re.search(r"当前环节：([^\n（]+)", turn_block(prompt))
    return found.group(1).strip() if found else ""


def default_script(agent, prompt, n):
    """允许 [PASS] 时就 PASS，否则回一句带编号的话（claude-1、gpt-2…）。"""
    if "[PASS]" in turn_block(prompt):
        return "[PASS]"
    return "%s-%d" % (agent.key, n)


class Harness(object):
    """临时目录 + 三个按脚本说话的模拟模型。"""

    def __init__(self, scripts=None, delay=0):
        self.tmp = tempfile.mkdtemp(prefix="roundtable-test-")
        cfg = config._merge(config.DEFAULTS, {})
        self.app = App(cfg, mock=True,
                       data_dir=os.path.join(self.tmp, "data"),
                       workspace_dir=os.path.join(self.tmp, "ws"))
        for key, agent in self.app.agents.items():
            agent.delay = delay
            agent.script = (scripts or {}).get(key) or default_script
        self.app.refresh_agents()

    def send(self, text, mode="discuss", wait=True, **opts):
        res = self.app.orch.submit(text, mode, opts)
        if wait:
            self.app.orch.wait(20)
        return res

    def kinds(self):
        return [(m["sender"], m["kind"]) for m in self.app.room.messages]

    def agent(self, key):
        return self.app.agents[key]

    def close(self):
        self.app.orch.stop()
        self.app.orch.wait(5)
        shutil.rmtree(self.tmp, ignore_errors=True)


class Base(unittest.TestCase):
    def make(self, scripts=None, delay=0):
        harness = Harness(scripts, delay)
        self.addCleanup(harness.close)
        return harness


class TextRulesTest(unittest.TestCase):
    def test_mentions(self):
        self.assertEqual(parse_mentions("@GPT 你怎么看？@Claude你呢"), (["gpt", "claude"], False))
        self.assertEqual(parse_mentions("@ChatGPT 和 @gemini"), (["gpt", "gemini"], False))
        self.assertEqual(parse_mentions("@所有人 都说说"), ([], True))
        self.assertEqual(parse_mentions("邮箱是 a@b.com，没有点名"), ([], False))

    def test_models_mentions_count_only_when_they_ask_for_a_reply(self):
        # 真的在请对方回应
        self.assertEqual(requested_mentions("这个数字我不确定。@GPT 请核实一下。"), ["gpt"])
        self.assertEqual(requested_mentions("成本这一点 @Gemini 你怎么看？"), ["gemini"])
        self.assertEqual(requested_mentions("@Claude could you double-check the date?"), ["claude"])
        # 只是提到对方（这几句都来自真实的模型发言）
        self.assertEqual(requested_mentions("我最初说约 5–10%，被 @GPT 纠正为 3.14 文档给出的约 1%–8%。"), [])
        self.assertEqual(requested_mentions("同意 @Gemini，压测之外还要验证共享状态的并发正确性。"), [])
        self.assertEqual(requested_mentions("接受两处修正：@GPT 的 1%–8% 更精确；@Gemini 说的共享内存收益也成立。"), [])
        # 一句是提到、另一句是请求：只算请求的那个
        self.assertEqual(requested_mentions("同意 @GPT 的结论。\n@Gemini 能否补充线程池的配置？"), ["gemini"])

    def test_pass(self):
        for text in ("[PASS]", " [pass] ", "【PASS】", "[PASS]。", "PASS"):
            self.assertTrue(is_pass(text), text)
        for text in ("", "我同意，没有补充。", "关于 [PASS] 这个约定，我想详细地多说几句我的看法和理由。"):
            self.assertFalse(is_pass(text), text)

    def test_clean_reply(self):
        self.assertEqual(clean_reply("Claude：我认为可以", "Claude"), "我认为可以")
        self.assertEqual(clean_reply("**[GPT]**: ok", "GPT"), "ok")
        self.assertEqual(clean_reply("Claude 说得对", "GPT"), "Claude 说得对")


class DiscussTest(Base):
    def test_round_robin_until_nobody_has_more_to_say(self):
        h = self.make()
        h.send("问题一")
        self.assertEqual(h.kinds(), [
            ("user", "chat"),
            ("claude", "chat"), ("gpt", "chat"), ("gemini", "chat"),
            # 第二轮：Claude、GPT 表示没有补充；Gemini 发言之后没人说过新内容，所以不再问它
            ("claude", "pass"), ("gpt", "pass"),
            ("system", "system"),
        ])
        self.assertIn("没有新的补充", h.app.room.messages[-1]["text"])
        self.assertIsNone(h.app.orch.run)

    def test_each_model_sees_what_the_others_said(self):
        h = self.make()
        h.send("问题一")
        claude, gpt, gemini = h.agent("claude"), h.agent("gpt"), h.agent("gemini")

        # 第一次发言：带开场说明；能看到在它之前说话的人，看不到之后的
        self.assertIn("【参与者】", claude.prompts[0])
        self.assertIn("问题一", claude.prompts[0])
        self.assertNotIn("gpt-1", claude.prompts[0])
        self.assertIn('<message from="用户">\n问题一', gpt.prompts[0])
        self.assertIn('<message from="Claude">\nclaude-1', gpt.prompts[0])
        self.assertIn("claude-1", gemini.prompts[0])
        self.assertIn("gpt-1", gemini.prompts[0])

        # 第二次发言：续接自己的会话，只收到没看过的、别人说的话
        self.assertEqual(claude.sessions[0], None)
        self.assertTrue(claude.sessions[1])
        self.assertNotIn("【参与者】", claude.prompts[1])
        self.assertIn("gpt-1", claude.prompts[1])
        self.assertIn("gemini-1", claude.prompts[1])
        self.assertNotIn("问题一", claude.prompts[1])
        self.assertNotIn("claude-1", claude.prompts[1])
        self.assertIn("[PASS]", turn_block(claude.prompts[1]))
        self.assertNotIn("[PASS]", turn_block(claude.prompts[0]))

    def test_first_speaker_rotates(self):
        h = self.make()
        h.send("问题一")
        mark = len(h.app.room.messages)
        h.send("问题二")
        self.assertEqual(h.app.room.messages[mark + 1]["sender"], "gpt")

    def test_mention_limits_who_answers_and_others_catch_up_later(self):
        h = self.make()
        h.send("@GPT 你怎么看？")
        self.assertEqual(h.kinds(), [("user", "chat"), ("gpt", "chat")])
        self.assertEqual(h.agent("claude").prompts, [])

        h.send("@所有人 都说说")
        # Claude 之前没参与，第一次发言时要把之前的来回都补给它
        first = h.agent("claude").prompts[0]
        self.assertIn("@GPT 你怎么看？", first)
        self.assertIn("gpt-1", first)

    def test_a_model_can_pull_another_one_in(self):
        def claude(agent, prompt, n):
            return "我的看法是甲。@Gemini 请补充乙" if n == 1 else default_script(agent, prompt, n)

        h = self.make({"claude": claude})
        h.send("@Claude 先说")
        self.assertEqual(h.kinds(), [
            ("user", "chat"),
            ("claude", "chat"),
            ("gemini", "chat"),       # 被 Claude 点名后加入
            ("claude", "pass"),
            ("system", "system"),
        ])
        self.assertEqual(h.agent("gpt").prompts, [])

    def test_merely_referring_to_another_model_does_not_pull_it_in(self):
        def claude(agent, prompt, n):
            return "我最初的数字被 @GPT 纠正过，现在以文档为准。"

        h = self.make({"claude": claude})
        h.send("@Claude 你被纠正的是哪个数字？")
        self.assertEqual(h.kinds(), [("user", "chat"), ("claude", "chat")])
        self.assertEqual(h.agent("gpt").prompts, [])

    def test_error_does_not_advance_the_cursor(self):
        def gpt(agent, prompt, n):
            return TurnResult(error="boom") if n == 1 else "gpt-迟到的回答"

        h = self.make({"gpt": gpt})
        h.send("问题")
        self.assertIn(("gpt", "error"), h.kinds())
        retry = h.agent("gpt").prompts[1]
        # 上次失败了，所以这次要把它错过的内容全部重新给它
        for expected in ("【参与者】", "问题", "claude-1", "gemini-1"):
            self.assertIn(expected, retry)
        self.assertIn(("gpt", "chat"), h.kinds())

    def test_lost_session_restarts_with_full_history(self):
        h = self.make()
        h.send("@Claude 第一问")
        claude = h.agent("claude")
        claude.fail_resume = True
        h.send("@Claude 第二问")
        self.assertEqual(len(claude.prompts), 3)          # 第一问、续接失败、带全量记录重开
        self.assertTrue(claude.sessions[1])
        self.assertIsNone(claude.sessions[2])
        for expected in ("【参与者】", "第一问", "你（Claude）", "claude-1", "第二问"):
            self.assertIn(expected, claude.prompts[2])
        self.assertEqual(h.kinds()[-1], ("claude", "chat"))
        trail = h.app.room.messages[-1]["meta"]["trail"]
        self.assertTrue(any("重新开始" in item["label"] for item in trail))

    def test_interjection_reaches_everyone(self):
        gate, started = threading.Event(), threading.Event()

        def claude(agent, prompt, n):
            if n == 1:
                started.set()
                gate.wait(5)
            return default_script(agent, prompt, n)

        h = self.make({"claude": claude})
        h.send("第一问", wait=False)
        self.assertTrue(started.wait(5))
        res = h.app.orch.submit("补充：还要考虑成本", "discuss", {})
        self.assertTrue(res.get("interjected"))
        gate.set()
        h.app.orch.wait(20)
        self.assertIn("补充：还要考虑成本", h.agent("gpt").prompts[0])
        # Claude 开口时还没有这条插话，所以它在下一轮收到
        self.assertNotIn("补充：还要考虑成本", h.agent("claude").prompts[0])
        self.assertIn("补充：还要考虑成本", h.agent("claude").prompts[1])

    def test_stop(self):
        def slow(agent, prompt, n):
            return "很长的回答。" * 200

        h = self.make({"claude": slow, "gpt": slow, "gemini": slow}, delay=0.02)
        h.send("问题", wait=False)
        time.sleep(0.3)
        self.assertIsNotNone(h.app.orch.run)
        self.assertEqual(len(h.app.orch.live_public()), 1)
        h.app.orch.stop()
        h.app.orch.wait(10)
        self.assertIsNone(h.app.orch.run)
        self.assertEqual(h.app.orch.live_public(), [])
        self.assertEqual(h.kinds(), [("user", "chat"), ("system", "system")])
        self.assertEqual(h.app.room.messages[-1]["text"], "已停止。")

    def test_skip_interrupts_one_model_and_the_rest_carry_on(self):
        started = threading.Event()

        def stuck(agent, prompt, n):
            started.set()
            return "没完没了的回答。" * 400

        h = self.make({"claude": stuck})
        h.agent("claude").delay = 0.02
        h.send("问题", wait=False)
        self.assertTrue(started.wait(5))
        time.sleep(0.1)
        turn_id = h.app.orch.live_public()[0]["id"]
        self.assertTrue(h.app.orch.skip(turn_id)["ok"])
        self.assertFalse(h.app.orch.skip("no-such-turn")["ok"])
        h.agent("claude").script = default_script      # 之后恢复正常
        h.agent("claude").delay = 0
        h.app.orch.wait(20)

        first = [m for m in h.app.room.messages if m["sender"] == "claude"][0]
        self.assertEqual(first["kind"], "pass")
        self.assertTrue(first["meta"]["skipped"])
        # 其余两位照常发言，而且不会被告知「Claude 没有补充」——它只是被跳过了
        self.assertIn(("gpt", "chat"), h.kinds())
        self.assertIn(("gemini", "chat"), h.kinds())
        self.assertNotIn("没有补充", h.agent("gpt").prompts[0])
        # 被跳过不等于放弃：下一轮它仍然会被问到，并补上错过的内容
        self.assertGreaterEqual(len(h.agent("claude").prompts), 2)
        self.assertIn("gpt-1", h.agent("claude").prompts[1])

    def test_unexpected_exception_becomes_an_error_message(self):
        def broken(agent, prompt, n):
            raise RuntimeError("适配器内部炸了")

        h = self.make({"gpt": broken})
        h.send("问题")
        errors = [m for m in h.app.room.messages if m["kind"] == "error"]
        self.assertEqual([m["sender"] for m in errors], ["gpt", "gpt"])   # 两轮都试过，两轮都如实报错
        self.assertIn("适配器内部炸了", errors[0]["text"])
        self.assertEqual(h.app.orch.live_public(), [])                   # 没有卡住的发言
        self.assertIn(("claude", "chat"), h.kinds())
        self.assertIn(("gemini", "chat"), h.kinds())
        self.assertIsNone(h.app.orch.run)

    def test_summary_and_continue_actions(self):
        h = self.make()
        h.send("问题")
        before = len(h.app.room.messages)
        self.assertTrue(h.app.orch.action("summary", {"lead": "gemini"})["ok"])
        h.app.orch.wait(10)
        added = h.app.room.messages[before:]
        self.assertEqual([(m["sender"], m["kind"]) for m in added], [("gemini", "chat")])
        self.assertEqual(phase_of(h.agent("gemini").prompts[-1]), "总结")
        self.assertFalse(h.app.orch.action("nonsense")["ok"])


class ReviewTest(Base):
    @staticmethod
    def script(agent, prompt, n):
        phase = phase_of(prompt)
        if phase == "独立方案":
            return "方案-" + agent.key
        if phase == "交叉评审":
            return "评审-" + agent.key
        if phase == "收敛分歧":
            return "[PASS]"
        return "最终定稿全文"

    def test_blind_proposals_then_critique_then_final_document(self):
        h = self.make(dict((k, self.script) for k in ("claude", "gpt", "gemini")))
        h.send("该选哪个方案？", mode="review", lead="gpt")

        phases = [m["text"] for m in h.app.room.messages if m["kind"] == "phase"]
        self.assertEqual(phases, ["独立方案", "交叉评审", "收敛分歧", "定稿"])

        for key in ("claude", "gpt", "gemini"):
            agent = h.agent(key)
            others = [k for k in ("claude", "gpt", "gemini") if k != key]
            # 独立方案：看不到任何别人的方案
            self.assertFalse(any("方案-" + o in agent.prompts[0] for o in others))
            # 交叉评审：看得到另外两位的方案，看不到任何人的评审
            for o in others:
                self.assertIn("方案-" + o, agent.prompts[1])
            self.assertNotIn("评审-", agent.prompts[1])
            # 收敛：这时才看到别人的评审
            for o in others:
                self.assertIn("评审-" + o, agent.prompts[2])

        last_chat = [m for m in h.app.room.messages if m["kind"] == "chat"][-1]
        self.assertEqual((last_chat["sender"], last_chat["text"]), ("gpt", "最终定稿全文"))
        path = os.path.join(h.app.room.workspace, "评审结论-01.md")
        with open(path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "最终定稿全文\n")
        self.assertIn("评审结论-01.md", h.app.room.messages[-1]["text"])

    def test_single_model_falls_back_to_plain_answer(self):
        h = self.make()
        h.app.update_agent("gpt", {"enabled": False})
        h.app.update_agent("gemini", {"enabled": False})
        h.send("问题", mode="review")
        self.assertEqual(h.kinds(), [("user", "chat"), ("claude", "chat")])


class ResearchTest(Base):
    @staticmethod
    def script(feedback):
        def run(agent, prompt, n):
            phase = phase_of(prompt)
            if phase == "分工":
                return "分工方案"
            if phase == "分头调研":
                return "发现-" + agent.key
            if phase == "交叉核查":
                return "核查-" + agent.key
            if phase == "成稿":
                return "报告摘要"
            if phase == "审稿":
                return ("意见-" + agent.key) if feedback else "[PASS]"
            return "修订说明"
        return run

    def make_research(self, feedback, write_files):
        h = self.make(dict((k, self.script(feedback)) for k in ("claude", "gpt", "gemini")))
        for agent in h.app.agents.values():
            agent.write_files = write_files
        h.send("调研一下某个主题", mode="research", lead="claude")
        return h

    def test_pipeline_with_review_feedback(self):
        h = self.make_research(feedback=True, write_files=True)
        phases = [m["text"] for m in h.app.room.messages if m["kind"] == "phase"]
        self.assertEqual(phases, ["分工", "分头调研", "交叉核查", "成稿", "审稿", "修订定稿"])
        # 分工、成稿、修订由主笔完成；审稿由另外两位完成
        by_phase = {}
        for m in h.app.room.messages:
            if m["kind"] == "chat" and m["sender"] != "user":
                by_phase.setdefault(m["meta"]["phase_title"], []).append(m["sender"])
        self.assertEqual(by_phase["分工"], ["claude"])
        self.assertEqual(sorted(by_phase["分头调研"]), ["claude", "gemini", "gpt"])
        self.assertEqual(by_phase["成稿"], ["claude"])
        self.assertEqual(by_phase["审稿"], ["gpt", "gemini"])
        self.assertEqual(by_phase["修订定稿"], ["claude"])
        self.assertTrue(os.path.exists(os.path.join(h.app.room.workspace, "调研报告-01.md")))
        self.assertEqual([f["path"] for f in h.app.room.files()], ["调研报告-01.md"])

    def test_no_feedback_skips_revision_and_missing_file_is_backfilled(self):
        h = self.make_research(feedback=False, write_files=False)
        phases = [m["text"] for m in h.app.room.messages if m["kind"] == "phase"]
        self.assertEqual(phases, ["分工", "分头调研", "交叉核查", "成稿", "审稿"])
        # 主笔没有真的写文件：用它的发言内容兜底，保证工作区里有这份文档
        with open(os.path.join(h.app.room.workspace, "调研报告-01.md"), "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "报告摘要\n")


class EventsAndPersistenceTest(Base):
    def test_event_stream_is_consistent(self):
        h = self.make()
        sub = h.app.bus.subscribe(h.app.snapshot)
        h.send("问题一")
        events = []
        while not sub.empty():
            events.append(json.loads(sub.get_nowait()))
        self.assertEqual(events[0]["type"], "snapshot")
        self.assertEqual([e["seq"] for e in events], sorted(e["seq"] for e in events))

        texts, ended = {}, {}
        for ev in events:
            if ev["type"] == "turn.start":
                texts[ev["turn"]["id"]] = ""
            elif ev["type"] == "turn.delta":
                texts[ev["turn"]] += ev["text"]
            elif ev["type"] == "turn.end":
                ended[ev["turn"]] = ev
        self.assertEqual(set(texts), set(ended))
        for turn_id, ev in ended.items():
            if ev["kind"] == "chat":
                self.assertEqual(texts[turn_id], ev["message"]["text"])
        runs = [e for e in events if e["type"] == "run"]
        self.assertIsNotNone(runs[0]["run"])
        self.assertIsNone(runs[-1]["run"])

    def test_room_survives_restart(self):
        h = self.make()
        h.send("问题一")
        rid = h.app.room.id
        reopened = h.app.store.open(rid)
        self.assertEqual(len(reopened.messages), len(h.app.room.messages))
        self.assertEqual(reopened.title, "问题一")
        self.assertEqual(reopened.agents, h.app.room.agents)
        self.assertTrue(reopened.agents["claude"]["session"])

    def test_new_room_and_switch_back(self):
        h = self.make()
        first = h.app.room.id
        self.assertEqual(h.app.new_room()["room"], first)     # 空话题不重复创建
        h.send("@Claude 问题一")
        second = h.app.new_room()["room"]
        self.assertNotEqual(second, first)
        self.assertEqual(h.app.room.messages, [])
        self.assertTrue(h.app.open_room(first)["ok"])
        self.assertEqual(len(h.app.room.messages), 2)
        self.assertFalse(h.app.open_room("../../etc")["ok"])

    def test_file_access_stays_inside_workspace(self):
        h = self.make()
        with open(os.path.join(h.app.room.workspace, "a.md"), "w", encoding="utf-8") as fh:
            fh.write("# 标题")
        self.assertEqual(h.app.read_file("a.md")["text"], "# 标题")
        self.assertIsNone(h.app.read_file("../room.json"))
        self.assertIsNone(h.app.read_file("/etc/hosts"))
        self.assertIsNone(h.app.read_file("missing.md"))


class HttpTest(Base):
    def setUp(self):
        self.h = self.make()
        self.server = make_server(self.h.app, 0)
        self.port = self.server.server_address[1]
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.shutdown)

    def shutdown(self):
        self.server.stopping.set()
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        send_headers = {}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            send_headers["Content-Type"] = "application/json"
        send_headers.update(headers or {})
        conn.request(method, path, body=payload, headers=send_headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def test_pages_and_state(self):
        resp, data = self.request("GET", "/")
        self.assertEqual(resp.status, 200)
        self.assertIn("text/html", resp.getheader("Content-Type"))
        self.assertIn("default-src 'self'", resp.getheader("Content-Security-Policy"))
        resp, data = self.request("GET", "/api/state")
        state = json.loads(data.decode("utf-8"))
        self.assertEqual([a["key"] for a in state["agents"]], ["claude", "gpt", "gemini"])
        self.assertEqual(self.request("GET", "/static/../server.py")[0].status, 404)
        self.assertEqual(self.request("GET", "/api/file?path=../../etc/hosts")[0].status, 404)

    def test_send_runs_a_discussion(self):
        resp, data = self.request("POST", "/api/send", {"text": "@Claude 你好", "mode": "discuss"})
        self.assertEqual(resp.status, 200)
        self.h.app.orch.wait(10)
        self.assertEqual(self.h.kinds(), [("user", "chat"), ("claude", "chat")])

    def test_rejects_cross_site_and_malformed_requests(self):
        body = {"text": "hi"}
        evil_origin = {"Origin": "http://evil.example"}
        self.assertEqual(self.request("POST", "/api/send", body, evil_origin)[0].status, 403)
        rebinding = {"Host": "evil.example:%d" % self.port}
        self.assertEqual(self.request("GET", "/api/state", headers=rebinding)[0].status, 403)
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        self.assertEqual(self.request("POST", "/api/send", body, form)[0].status, 415)
        self.assertEqual(self.request("POST", "/api/agent", {"key": "gpt", "model": "a b;rm"})[0].status, 400)
        self.assertEqual(self.h.kinds(), [])

    def test_second_launch_finds_the_running_instance(self):
        from roundtable.__main__ import find_running

        marker = os.path.join(self.h.tmp, "server.json")
        with open(marker, "w", encoding="utf-8") as fh:
            json.dump({"port": self.port}, fh)
        rooms_dir = self.h.app.store.rooms_dir
        self.assertEqual(find_running(rooms_dir, marker), self.port)
        # 端口上确实有个圆桌，但管的是另一份数据：不能复用
        self.assertIsNone(find_running("/somewhere/else/rooms", marker))
        self.assertIsNone(find_running(rooms_dir, os.path.join(self.h.tmp, "missing.json")))

    def test_event_stream_starts_with_snapshot(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/api/events")
        resp = conn.getresponse()
        self.assertIn("text/event-stream", resp.getheader("Content-Type"))
        line = resp.fp.readline().decode("utf-8")
        self.assertTrue(line.startswith("data: "))
        first = json.loads(line[len("data: "):])
        self.assertEqual(first["type"], "snapshot")
        self.assertEqual(first["state"]["room"]["id"], self.h.app.room.id)
        conn.close()


if __name__ == "__main__":
    unittest.main()
