# -*- coding: utf-8 -*-
"""房间：一场圆桌的共享对话记录、各模型的会话游标，以及共享工作区。

落盘结构：
    data/rooms/<房间id>/room.json        房间状态（标题、各模型的会话 id 和已读位置）
    data/rooms/<房间id>/messages.jsonl   对话记录，一行一条
    workspace/<房间id>/                  三个模型共用的文件夹
"""
import json
import os
import re
import threading
import time
import uuid

ROOM_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")


def make_title(text, limit=36):
    first = ""
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            first = line
            break
    first = re.sub(r"\s+", " ", first)
    return first if len(first) <= limit else first[:limit] + "…"


class Room(object):
    def __init__(self, room_dir, workspace, state):
        self.dir = room_dir
        self.workspace = workspace
        self.id = state["id"]
        self.title = state.get("title") or ""
        self.created = state.get("created") or time.time()
        self.updated = state.get("updated") or self.created
        # 每个模型：{"session": 该命令行自己的会话 id, "seen": 已经转发给它的消息条数}
        self.agents = state.get("agents") or {}
        self.messages = []
        self._lock = threading.RLock()

    # ---------------------------------------------------------------- 路径
    @property
    def state_path(self):
        return os.path.join(self.dir, "room.json")

    @property
    def log_path(self):
        return os.path.join(self.dir, "messages.jsonl")

    # ---------------------------------------------------------------- 状态
    def agent_state(self, key):
        with self._lock:
            st = self.agents.get(key)
            if st is None:
                st = {"session": None, "seen": 0}
                self.agents[key] = st
            return st

    def add_message(self, sender, kind, text, meta=None):
        """追加一条记录。kind：chat 发言 / pass 无补充 / error 出错 / phase 环节分隔 / system 提示。"""
        with self._lock:
            msg = {
                "id": "m%d" % (len(self.messages) + 1),
                "idx": len(self.messages),
                "sender": sender,
                "kind": kind,
                "text": text or "",
                "ts": time.time(),
                "meta": meta or {},
            }
            self.messages.append(msg)
            if not self.title and sender == "user" and kind == "chat":
                self.title = make_title(text)
            self.updated = msg["ts"]
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(msg, ensure_ascii=False) + "\n")
            self.save()
            return msg

    def save(self):
        with self._lock:
            state = {
                "id": self.id,
                "title": self.title,
                "created": self.created,
                "updated": self.updated,
                "count": len(self.messages),
                "agents": self.agents,
            }
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(state, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.state_path)

    def public(self):
        return {
            "id": self.id,
            "title": self.title,
            "created": self.created,
            "updated": self.updated,
            "workspace": self.workspace,
        }

    # ---------------------------------------------------------------- 工作区文件
    def files(self, limit=300):
        out = []
        for dirpath, dirnames, filenames in os.walk(self.workspace):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                full = os.path.join(dirpath, name)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                out.append({
                    "path": os.path.relpath(full, self.workspace),
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                })
                if len(out) >= limit:
                    return out
        return out

    def resolve_file(self, rel):
        """把相对路径解析成工作区内的真实路径；越界或不存在则返回 None。"""
        if not rel or "\x00" in rel:
            return None
        base = os.path.realpath(self.workspace)
        full = os.path.realpath(os.path.join(base, rel))
        if full != base and not full.startswith(base + os.sep):
            return None
        return full if os.path.isfile(full) else None

    def next_file_name(self, prefix, ext=".md"):
        """给本次产出的文档起一个不重名的文件名，例如 调研报告-02.md。"""
        n = 1
        while os.path.exists(os.path.join(self.workspace, "%s-%02d%s" % (prefix, n, ext))):
            n += 1
        return "%s-%02d%s" % (prefix, n, ext)


class RoomStore(object):
    def __init__(self, data_dir, workspace_dir):
        self.rooms_dir = os.path.join(data_dir, "rooms")
        self.workspace_dir = workspace_dir
        os.makedirs(self.rooms_dir, exist_ok=True)
        os.makedirs(self.workspace_dir, exist_ok=True)

    def create(self):
        rid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        room_dir = os.path.join(self.rooms_dir, rid)
        workspace = os.path.join(self.workspace_dir, rid)
        os.makedirs(room_dir, exist_ok=True)
        os.makedirs(workspace, exist_ok=True)
        room = Room(room_dir, workspace, {"id": rid})
        room.save()
        return room

    def open(self, rid):
        if not ROOM_ID_RE.match(rid or ""):
            return None
        room_dir = os.path.join(self.rooms_dir, rid)
        state_path = os.path.join(room_dir, "room.json")
        if not os.path.isfile(state_path):
            return None
        try:
            with open(state_path, "r", encoding="utf-8") as fh:
                state = json.load(fh)
        except (ValueError, OSError):
            return None
        state["id"] = rid
        workspace = os.path.join(self.workspace_dir, rid)
        os.makedirs(workspace, exist_ok=True)
        room = Room(room_dir, workspace, state)
        log_path = room.log_path
        if os.path.isfile(log_path):
            with open(log_path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    msg["idx"] = len(room.messages)
                    room.messages.append(msg)
        # 游标不能超过实际的消息条数（比如记录文件被手动删过）
        for st in room.agents.values():
            st["seen"] = max(0, min(int(st.get("seen") or 0), len(room.messages)))
        return room

    def list(self):
        out = []
        try:
            names = os.listdir(self.rooms_dir)
        except OSError:
            names = []
        for rid in names:
            state_path = os.path.join(self.rooms_dir, rid, "room.json")
            if not ROOM_ID_RE.match(rid) or not os.path.isfile(state_path):
                continue
            try:
                with open(state_path, "r", encoding="utf-8") as fh:
                    state = json.load(fh)
            except (ValueError, OSError):
                continue
            out.append({
                "id": rid,
                "title": state.get("title") or "",
                "updated": state.get("updated") or 0,
                "count": state.get("count") or 0,
            })
        out.sort(key=lambda r: r["updated"], reverse=True)
        return out

    def latest(self):
        rooms = self.list()
        return self.open(rooms[0]["id"]) if rooms else None
