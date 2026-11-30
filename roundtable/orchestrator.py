# -*- coding: utf-8 -*-
"""协作编排引擎：决定谁在什么时候发言、每个模型能看到什么，并把每一轮发言跑完。

核心机制只有三条：

1. 共享记录 + 各自的游标。房间里只有一份对话记录；每个模型记着「已经转发给我的条数」。
   轮到它时，把它没看过的、别人说的话原样转发过去——这就是模型之间的「直接沟通」。
   模型自己说过的话留在它自己的命令行会话里，不重复发送。
2. 并行环节互不可见。并行环节里所有人拿到的都是环节开始那一刻的记录，
   各自的产出要到下一个环节才会被别人看到。
3. 两个文字约定：@名字 点名让某位回应；[PASS] 表示没有补充。
"""
import itertools
import os
import re
import threading
import time
import traceback

from . import modes, prompts

PASS_RE = re.compile(r"^\s*[\[【(（]?\s*PASS\s*[\]】)）]?\s*[。.!！]?\s*$", re.I)
MENTION_RE = re.compile(
    r"@\s*(claude|chatgpt|gpt|codex|openai|gemini|google|anthropic|all|everyone|所有人|大家|全体)",
    re.I,
)
MENTION_MAP = {
    "claude": "claude", "anthropic": "claude",
    "gpt": "gpt", "chatgpt": "gpt", "codex": "gpt", "openai": "gpt",
    "gemini": "gemini", "google": "gemini",
}
EVERYONE = ("all", "everyone", "所有人", "大家", "全体")

# 会转发给模型的记录类型；环节分隔、系统提示、出错信息只给人看
SHARED_KINDS = ("chat", "pass")


def parse_mentions(text):
    """返回 (被点名的席位列表, 是否点名了所有人)。"""
    keys, everyone = [], False
    for found in MENTION_RE.finditer(text or ""):
        word = found.group(1).lower()
        if word in EVERYONE:
            everyone = True
        else:
            key = MENTION_MAP[word]
            if key not in keys:
                keys.append(key)
    return keys, everyone


SENTENCE_ENDS = "。！？!?\n"
REQUEST_HINT = re.compile(
    r"请|麻烦|能否|可否|能不能|帮忙|帮我|怎么看|你觉得|你认为|说说|"
    r"please|could you|can you|would you|what do you think|your take",
    re.I,
)


def requested_mentions(text):
    """模型发言里的 @名字，哪些是真的在「请对方回应」。

    实测发现模型只是提到别人时也爱写 @（「被 @GPT 纠正为…」），如果一律当成点名，
    被提到的人就会被拉进来多说一轮。所以这里只认「所在的那句话是提问或请求」的 @。
    （用户写的 @ 不走这里——用户点了谁就是谁。）
    """
    text = text or ""
    keys = []
    for found in MENTION_RE.finditer(text):
        word = found.group(1).lower()
        if word in EVERYONE:
            continue
        start = max(text.rfind(ch, 0, found.start()) for ch in SENTENCE_ENDS) + 1
        stops = [i for i in (text.find(ch, found.end()) for ch in SENTENCE_ENDS) if i >= 0]
        end = (min(stops) + 1) if stops else len(text)
        sentence = text[start:end].strip()
        if sentence.endswith(("？", "?")) or REQUEST_HINT.search(sentence):
            key = MENTION_MAP[word]
            if key not in keys:
                keys.append(key)
    return keys


def is_pass(text):
    text = (text or "").strip()
    if PASS_RE.match(text):
        return True
    return len(text) <= 24 and "[PASS]" in text.upper()


def clean_reply(text, name):
    """去掉模型偶尔自己加在开头的名字标签（「Claude：」之类）。"""
    text = (text or "").strip()
    pattern = r"^(?:\*\*)?[\[【]?%s[\]】]?(?:\*\*)?\s*[:：]\s*" % re.escape(name)
    return re.sub(pattern, "", text, count=1, flags=re.I).strip()


class Outcome(object):
    def __init__(self, kind, text="", message=None):
        self.kind = kind          # chat / pass / error / cancelled
        self.text = text
        self.message = message


class Orchestrator(object):
    def __init__(self, app):
        self.app = app
        self.bus = app.bus
        self.lock = app.bus.lock
        self.run = None           # 当前运行的公开状态；None 表示空闲
        self.live = {}            # 正在进行中的发言：turn id -> dict
        self._cancel = threading.Event()      # 停止整场协作
        self._turn_cancels = {}               # 只打断某一位这一轮：turn id -> Event
        self._interject = threading.Event()
        self._turn_ids = itertools.count(1)
        self._run_ids = itertools.count(1)
        self._thread = None
        self._files_sig = None

    # ================================================================ 对外接口
    def submit(self, text, mode="discuss", opts=None):
        """用户发来一条消息。空闲时启动一次协作；进行中则作为插话加入。"""
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "empty"}
        self.app.wait_checked(45)
        with self.lock:
            room = self.app.room
            had_title = bool(room.title)
            msg = room.add_message("user", "chat", text)
            self.bus.publish("message", message=msg)
            if not had_title:
                self.bus.publish("rooms", rooms=self.app.store.list(), room=room.public())
            if self.run is not None:
                self._interject.set()
                return {"ok": True, "interjected": True}
            return self._start(mode, opts or {}, trigger=msg)

    def action(self, name, opts=None):
        """不带新消息的动作：summary（让某位总结）、continue（再讨论一轮）。"""
        if name not in ("summary", "continue"):
            return {"ok": False, "error": "unknown_action"}
        self.app.wait_checked(45)
        with self.lock:
            if self.run is not None:
                return {"ok": False, "error": "busy"}
            return self._start(name, opts or {}, trigger=None)

    def stop(self):
        with self.lock:
            if self.run is None:
                return {"ok": True, "idle": True}
            self._cancel.set()
            for event in self._turn_cancels.values():
                event.set()
            self.run["stopping"] = True
            self.bus.publish("run", run=dict(self.run))
            return {"ok": True}

    def skip(self, turn_id):
        """只打断某一位正在进行的这一轮（比如它搜个没完），整场协作继续往下走。"""
        with self.lock:
            live = self.live.get(turn_id)
            event = self._turn_cancels.get(turn_id)
            if live is None or event is None:
                return {"ok": False, "error": "not_found"}
            live["skipped"] = True
            event.set()
            return {"ok": True}

    def wait(self, timeout=None):
        """等当前这次运行结束（测试和退出时用）。"""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def run_public(self):
        return dict(self.run) if self.run is not None else None

    def live_public(self):
        turns = [dict(t, trail=[dict(i) for i in t["trail"]]) for t in self.live.values()]
        turns.sort(key=lambda t: t["started"])
        return turns

    # ================================================================ 启动与收尾
    def _start(self, mode, opts, trigger):
        app = self.app
        room = app.room
        usable = app.usable_agents()
        if not usable:
            msg = room.add_message(
                "system", "system",
                "没有可用的模型：请在上方的席位里确认至少有一个模型已经安装、登录并启用。")
            self.bus.publish("message", message=msg)
            return {"ok": False, "error": "no_agents"}

        participants = list(usable)
        if mode == "discuss" and trigger is not None:
            mentioned, everyone = parse_mentions(trigger["text"])
            picked = [k for k in mentioned if k in usable]
            if picked and not everyone:
                participants = picked           # 只点了某几位：先由他们回应
            elif len(participants) > 1:
                # 没点名：每次换一位先开口，避免总是同一个模型定调
                asked = sum(1 for m in room.messages if m["sender"] == "user" and m["kind"] == "chat")
                shift = (asked - 1) % len(participants)
                participants = participants[shift:] + participants[:shift]

        lead = opts.get("lead")
        if lead not in participants:
            lead = participants[0]
        try:
            rounds = int(opts.get("rounds") or app.cfg.get("max_rounds") or 3)
        except (TypeError, ValueError):
            rounds = 3
        rounds = max(1, min(rounds, 8))

        plan = modes.build(mode, participants, lead, rounds, room)
        plan.available = list(usable)
        self._cancel.clear()
        self._interject.clear()
        self.run = {
            "id": next(self._run_ids),
            "mode": plan.mode,
            "label": plan.label,
            "phases": [{"key": p.key, "title": p.title, "hint": p.hint} for p in plan.phases],
            "phase": 0,
            "round": 0,
            "max_rounds": 0,
            "lead": plan.lead,
            "participants": list(plan.participants),
            "file": plan.file,
            "started": time.time(),
            "stopping": False,
        }
        self.bus.publish("run", run=dict(self.run))
        self._thread = threading.Thread(target=self._run_thread, args=(plan,),
                                        name="roundtable-run", daemon=True)
        self._thread.start()
        return {"ok": True, "run": self.run["id"]}

    def _run_thread(self, plan):
        reason = "done"
        try:
            for index, phase in enumerate(plan.phases):
                if self._cancel.is_set():
                    break
                if phase.needs and not plan.chats.get(phase.needs):
                    continue
                self._enter_phase(plan, index, phase)
                getattr(self, "_phase_" + phase.kind)(plan, phase)
            if self._cancel.is_set():
                reason = "stopped"
        except Exception:
            reason = "error"
            traceback.print_exc()
            with self.lock:
                msg = self.app.room.add_message(
                    "system", "system", "编排过程出错，已中止本次运行（详情见终端输出）。")
                self.bus.publish("message", message=msg)
        finally:
            self._finish(plan, reason)

    def _enter_phase(self, plan, index, phase):
        with self.lock:
            self.run["phase"] = index
            self.run["round"] = 0
            self.run["max_rounds"] = phase.rounds if phase.kind == "rounds" else 0
            if phase.announce:
                msg = self.app.room.add_message("system", "phase", phase.title, {
                    "mode": plan.mode, "label": plan.label, "index": index,
                    "total": len(plan.phases), "hint": phase.hint,
                })
                self.bus.publish("message", message=msg)
            self.bus.publish("run", run=dict(self.run))

    def _end_note(self, plan, reason):
        if reason == "stopped":
            return "已停止。"
        if reason != "done":
            return None
        has_file = bool(plan.file) and os.path.exists(os.path.join(self.app.room.workspace, plan.file))
        if plan.mode == "review" and has_file:
            return "评审完成，定稿已保存到共享工作区：%s" % plan.file
        if plan.mode == "research" and has_file:
            return "调研完成，报告在共享工作区：%s" % plan.file
        if plan.mode in ("discuss", "continue") and len(plan.participants) > 1 and not plan.failed:
            if plan.ended_quiet:
                return "讨论告一段落：各方都没有新的补充。"
            return "已到 %d 轮上限，讨论暂停。可以继续讨论，或让一位模型总结。" % plan.rounds_done
        return None

    def _finish(self, plan, reason):
        with self.lock:
            note = self._end_note(plan, reason)
            if note:
                msg = self.app.room.add_message("system", "system", note,
                                                {"end": True, "mode": plan.mode, "file": plan.file})
                self.bus.publish("message", message=msg)
            self.run = None
            self.bus.publish("run", run=None, reason=reason)
            self.bus.publish("rooms", rooms=self.app.store.list(), room=self.app.room.public())
        self._publish_files(force=True)

    # ================================================================ 各种环节
    def _who(self, plan, phase):
        if phase.who == "lead":
            return [plan.lead]
        if phase.who == "others":
            return [k for k in plan.participants if k != plan.lead]
        return list(plan.participants)

    def _phase_single(self, plan, phase):
        for key in self._who(plan, phase):
            if self._cancel.is_set():
                return
            outcome = self._turn(key, plan, phase, allow_pass=phase.allow_pass)
            if outcome.kind != "chat":
                continue
            if phase.save_as:
                self._save_document(plan, outcome.text, overwrite=True)
            elif phase.ensure_file:
                self._save_document(plan, outcome.text, overwrite=False)

    _phase_sequence = _phase_single

    def _phase_parallel(self, plan, phase):
        who = self._who(plan, phase)
        with self.lock:
            upto = len(self.app.room.messages)   # 所有人都只看到环节开始时的记录
        threads = [threading.Thread(target=self._turn, args=(key, plan, phase),
                                    kwargs={"upto": upto}, daemon=True)
                   for key in who]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    def _phase_rounds(self, plan, phase):
        order = self._who(plan, phase)
        passed = set()
        owed = set()              # 被点名、还没回应的人：这一次不能用 [PASS] 带过
        max_rounds = phase.rounds
        round_no = 0
        plan.ended_quiet = False
        while round_no < max_rounds:
            round_no += 1
            with self.lock:
                self.run["round"] = round_no
                self.run["max_rounds"] = max_rounds
                self.bus.publish("run", run=dict(self.run))
            spoke = 0
            failed = 0
            for key in list(order):
                if self._cancel.is_set():
                    return
                if key in passed:
                    continue
                if round_no > 1 and not self._has_news(key):
                    continue      # 自从它上次发言后没人说过新东西，不用再问它
                allow_pass = (phase.allow_pass and key not in owed
                              and (round_no > 1 or phase.pass_from_start))
                owed.discard(key)
                outcome = self._turn(key, plan, phase, round_no=round_no, allow_pass=allow_pass)
                if outcome.kind == "pass":
                    passed.add(key)
                elif outcome.kind == "error":
                    failed += 1
                elif outcome.kind == "chat":
                    spoke += 1
                    for other in requested_mentions(outcome.text):
                        if other == key or other not in plan.available:
                            continue
                        passed.discard(other)           # 被点名了：重新获得发言机会
                        owed.add(other)
                        if other not in order:
                            order.append(other)         # 原本没参加的也拉进来
                            max_rounds = max(max_rounds, round_no + 1)
                if self._interject.is_set():
                    # 用户插话：所有人都应该有机会回应
                    self._interject.clear()
                    passed.clear()
                    max_rounds = max(max_rounds, round_no + 1)
            plan.rounds_done = round_no
            if self._cancel.is_set():
                return
            if spoke == 0 and failed:
                plan.failed = True          # 这一轮只有报错、没人说话：不必再写「告一段落」
                break
            if spoke == 0 or all(k in passed for k in order) or len(order) == 1:
                plan.ended_quiet = True
                break
        with self.lock:
            plan.participants = list(order)

    def _has_news(self, key):
        room = self.app.room
        with self.lock:
            seen = room.agent_state(key).get("seen", 0)
            return any(m["sender"] != key and m["kind"] == "chat" for m in room.messages[seen:])

    # ================================================================ 一轮发言
    def _turn(self, key, plan, phase, upto=None, round_no=None, allow_pass=False):
        """跑完某个模型的一轮发言。任何意外都收敛成一条「出错」记录，不让整场协作卡死。"""
        try:
            return self._turn_body(key, plan, phase, upto, round_no, allow_pass)
        except Exception as exc:
            traceback.print_exc()
            with self.lock:
                for turn_id, live in list(self.live.items()):
                    if live["agent"] != key:
                        continue
                    self.live.pop(turn_id, None)
                    self._turn_cancels.pop(turn_id, None)
                    message = self.app.room.add_message(
                        key, "error", "内部错误：%s" % exc,
                        {"phase": phase.key, "phase_title": phase.title, "round": round_no,
                         "trail": live["trail"]})
                    self.bus.publish("turn.end", turn=turn_id, kind="error", message=message)
            return Outcome("error")

    def _turn_body(self, key, plan, phase, upto, round_no, allow_pass):
        app = self.app
        room = app.room
        agent = app.agents[key]
        names = app.names()
        state = room.agent_state(key)
        turn_id = "t%d" % next(self._turn_ids)
        live = {
            "id": turn_id, "agent": key, "phase": phase.key, "phase_title": phase.title,
            "round": round_no, "text": "", "trail": [],
            "model": agent.model or agent.seen_model or "", "started": time.time(),
        }
        cancel = threading.Event()
        with self.lock:
            if upto is None:
                upto = len(room.messages)
            if self._cancel.is_set():
                cancel.set()
            self._turn_cancels[turn_id] = cancel
            self.live[turn_id] = live
            self.bus.publish("turn.start", turn=dict(live, trail=[]))

        def emit(event):
            etype = event.get("type")
            wrote = False
            with self.lock:
                if turn_id not in self.live:
                    return
                if etype == "delta":
                    piece = event.get("text") or ""
                    live["text"] += piece
                    self.bus.publish("turn.delta", turn=turn_id, text=piece)
                elif etype == "segment_end":
                    # 这段话之后它去用工具了：把这段话收进「过程」，正文清空等最终回复
                    note = live["text"].strip()
                    live["text"] = ""
                    item = None
                    if note:
                        item = {"id": "note%d" % len(live["trail"]), "kind": "note",
                                "label": note[:800], "state": "done"}
                        live["trail"].append(item)
                    self.bus.publish("turn.trail", turn=turn_id, item=item, reset=True)
                elif etype == "activity":
                    aid = event.get("id") or ("act%d" % len(live["trail"]))
                    item = next((i for i in live["trail"] if i["id"] == aid), None)
                    if item is None:
                        if not event.get("kind") and not event.get("label"):
                            return
                        item = {"id": aid, "kind": event.get("kind") or "tool",
                                "label": event.get("label") or "", "state": event.get("state") or "active"}
                        live["trail"].append(item)
                    else:
                        for field in ("kind", "label", "state"):
                            if event.get(field):
                                item[field] = event[field]
                    wrote = item["kind"] == "write" and item["state"] == "done"
                    self.bus.publish("turn.trail", turn=turn_id, item=dict(item), reset=False)
                elif etype == "model":
                    live["model"] = event.get("model") or live["model"]
                    self.bus.publish("turn.meta", turn=turn_id, model=live["model"])
            if wrote:
                self._publish_files()

        instruction = prompts.instruction(
            phase.key, round_no=round_no, allow_pass=allow_pass,
            file=plan.file or "", n=len(plan.participants),
            names="、".join(names.get(k, k) for k in plan.participants),
        )
        timeout = float(app.cfg.get("turn_timeout_seconds") or 900)
        max_rounds = (self.run or {}).get("max_rounds") or 0
        result = None
        for attempt in (1, 2):
            fresh = not state.get("session")
            with self.lock:
                start = 0 if fresh else int(state.get("seen") or 0)
                pending = [m for m in room.messages[start:upto]
                           if m["kind"] in SHARED_KINDS and not m["meta"].get("skipped")
                           and (fresh or m["sender"] != key)]
            prompt = prompts.build_turn(
                agent=agent, roster=app.roster(), names=names, workspace=room.workspace,
                messages=pending, fresh=fresh, phase_title=phase.title,
                instruction_text=instruction, round_no=round_no, max_rounds=max_rounds,
            )
            result = agent.run_turn(prompt, state.get("session"), room.workspace,
                                    emit, cancel, timeout)
            lost = (result.error and not result.cancelled and not fresh and attempt == 1
                    and not live["text"] and not live["trail"])
            if not lost:
                break
            # 带着会话 id 去续接却什么都没产出：多半是那个会话已经不在了。
            # 丢掉它，带上完整记录开一个新会话再试一次。
            with self.lock:
                state["session"] = None
                state["seen"] = 0
            emit({"type": "activity", "kind": "note", "state": "done",
                  "label": "原来的会话无法续接，已带上完整对话记录重新开始"})

        text = ""
        with self.lock:
            self.live.pop(turn_id, None)
            self._turn_cancels.pop(turn_id, None)
            if result.session_id:
                state["session"] = result.session_id
            meta = {
                "phase": phase.key, "phase_title": phase.title, "round": round_no,
                "trail": live["trail"],
                "model": result.meta.get("model") or live.get("model") or "",
                "duration": round(time.time() - live["started"], 1),
            }
            for extra in ("usage", "rate_limit"):
                if extra in result.meta:
                    meta[extra] = result.meta[extra]
            message = None
            if result.cancelled and live.get("skipped") and not self._cancel.is_set():
                # 用户只跳过了这一位：留一条记号给人看，不转发给其他模型，也不推进它的已读位置
                kind = "skipped"
                message = room.add_message(key, "pass", "", dict(meta, skipped=True))
            elif result.cancelled:
                kind = "cancelled"
            elif result.error:
                kind = "error"
                message = room.add_message(key, "error", result.error, meta)
            else:
                text = clean_reply(result.text, agent.name)
                state["seen"] = max(int(state.get("seen") or 0), upto)
                if is_pass(text):
                    kind = "pass"
                    message = room.add_message(key, "pass", "", meta)
                else:
                    kind = "chat"
                    message = room.add_message(key, "chat", text, meta)
                    plan.chats[phase.key] = plan.chats.get(phase.key, 0) + 1
            room.save()
            self.bus.publish("turn.end", turn=turn_id, kind=kind, message=message)
            if "rate_limit" in result.meta or result.meta.get("model"):
                app.note_agent_runtime(key, result.meta)
        self._publish_files()
        return Outcome(kind, text, message)

    # ================================================================ 文档与文件
    def _save_document(self, plan, text, overwrite):
        if not plan.file:
            return
        path = os.path.join(self.app.room.workspace, plan.file)
        if os.path.exists(path) and not overwrite:
            return
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.rstrip() + "\n")
        self._publish_files()

    def _publish_files(self, force=False):
        files = self.app.room.files()
        sig = tuple((f["path"], f["size"], int(f["mtime"])) for f in files)
        with self.lock:
            if force or sig != self._files_sig:
                self._files_sig = sig
                self.bus.publish("files", files=files)
