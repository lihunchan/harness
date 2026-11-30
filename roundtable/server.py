# -*- coding: utf-8 -*-
"""本地 HTTP 服务：静态页面 + JSON 接口 + SSE 事件流。只监听 127.0.0.1。"""
import json
import mimetypes
import os
import queue
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import __version__, config
from .agents import build_agents
from .config import AGENT_ORDER
from .events import EventBus
from .orchestrator import Orchestrator
from .room import RoomStore

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
MAX_BODY = 2 * 1024 * 1024
MAX_PREVIEW = 600 * 1024
STATIC_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
MODEL_NAME = re.compile(r"^[A-Za-z0-9._:\[\]-]{0,80}$")

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
    ),
}


class App(object):
    """把配置、房间、三个席位和编排引擎组装在一起。"""

    def __init__(self, cfg, mock=False, data_dir=None, workspace_dir=None, config_path=None):
        self.cfg = cfg
        self.mock = mock
        self.config_path = config_path      # None 表示不落盘（测试用）
        self.bus = EventBus()
        self.store = RoomStore(data_dir or config.DATA_DIR, workspace_dir or config.WORKSPACE_DIR)
        self.agents = build_agents(cfg, mock=mock)
        self.room = self.store.latest() or self.store.create()
        self.runtime = {}                   # 席位 -> 运行中得到的信息（实际模型、订阅额度占用）
        self.orch = Orchestrator(self)
        self._checked = threading.Event()

    # ------------------------------------------------------------ 席位
    def start_checks(self):
        threading.Thread(target=self.refresh_agents, name="roundtable-checks", daemon=True).start()

    def refresh_agents(self):
        """检查三家命令行是否装好、是否已登录（要跑几条命令，放在后台线程里）。"""
        for key in AGENT_ORDER:
            self.agents[key].status(refresh=True)
        self._checked.set()
        self.publish_agents()

    def wait_checked(self, timeout):
        if not self._checked.is_set():
            self._checked.wait(timeout)

    def usable_agents(self):
        out = []
        for key in AGENT_ORDER:
            agent = self.agents[key]
            if agent.enabled and (agent.cached_status() or {}).get("ready"):
                out.append(key)
        return out

    def names(self):
        return dict((key, agent.name) for key, agent in self.agents.items())

    def roster(self):
        return [(self.agents[k].name, self.agents[k].vendor) for k in self.usable_agents()]

    def agents_public(self):
        out = []
        for key in AGENT_ORDER:
            info = self.agents[key].describe()
            info["runtime"] = self.runtime.get(key, {})
            out.append(info)
        return out

    def publish_agents(self):
        self.bus.publish("agents", agents=self.agents_public())

    def note_agent_runtime(self, key, meta):
        entry = self.runtime.setdefault(key, {})
        changed = False
        for field in ("model", "rate_limit"):
            if meta.get(field) and entry.get(field) != meta[field]:
                entry[field] = meta[field]
                changed = True
        if changed:
            self.publish_agents()

    def update_agent(self, key, patch):
        agent = self.agents.get(key)
        if agent is None:
            return {"ok": False, "error": "unknown_agent"}
        cfg = self.cfg["agents"][key]
        if "enabled" in patch:
            cfg["enabled"] = bool(patch["enabled"])
        if "model" in patch:
            model = str(patch["model"] or "").strip()
            if not MODEL_NAME.match(model):
                return {"ok": False, "error": "bad_model"}
            if cfg.get("model") != model:
                self.runtime.pop(key, None)
                agent.seen_model = ""
            cfg["model"] = model
        if "effort" in patch:
            effort = str(patch["effort"] or "").strip()
            if effort and effort not in agent.efforts:
                return {"ok": False, "error": "bad_effort"}
            cfg["effort"] = effort
        if self.config_path:
            config.save(self.cfg, self.config_path)
        self.publish_agents()
        return {"ok": True}

    def recheck(self):
        self._checked.clear()
        self.start_checks()
        return {"ok": True}

    # ------------------------------------------------------------ 房间
    def snapshot(self):
        room = self.room
        return {
            "version": __version__,
            "mock": self.mock,
            "room": room.public(),
            "messages": list(room.messages),
            "live": self.orch.live_public(),
            "run": self.orch.run_public(),
            "agents": self.agents_public(),
            "files": room.files(),
            "rooms": self.store.list(),
            "defaults": {"max_rounds": self.cfg.get("max_rounds", 3)},
        }

    def _switch(self, room):
        self.room = room
        self.orch._files_sig = None
        self.bus.publish("reset", state=self.snapshot())
        return {"ok": True, "room": room.id}

    def new_room(self):
        with self.bus.lock:
            if self.orch.run is not None:
                return {"ok": False, "error": "busy"}
            if not self.room.messages:
                return {"ok": True, "room": self.room.id}     # 当前就是空话题，不用再建
            return self._switch(self.store.create())

    def open_room(self, rid):
        with self.bus.lock:
            if self.orch.run is not None:
                return {"ok": False, "error": "busy"}
            room = self.store.open(str(rid or ""))
            if room is None:
                return {"ok": False, "error": "not_found"}
            return self._switch(room)

    def reveal(self, rel=None):
        """在访达里打开共享工作区（或定位到其中某个文件）。"""
        room = self.room
        target = room.resolve_file(rel) if rel else None
        argv = ["open", "-R", target] if target else ["open", room.workspace]
        try:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}

    def read_file(self, rel):
        full = self.room.resolve_file(rel)
        if not full:
            return None
        size = os.path.getsize(full)
        with open(full, "rb") as fh:
            raw = fh.read(MAX_PREVIEW)
        binary = b"\x00" in raw[:4096]
        return {
            "path": rel,
            "size": size,
            "truncated": size > len(raw),
            "binary": binary,
            "text": "" if binary else raw.decode("utf-8", "replace"),
        }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Roundtable/" + __version__

    def log_message(self, fmt, *args):      # 不把每个请求都打到终端
        pass

    @property
    def app(self):
        return self.server.app

    # ------------------------------------------------------------ 基础
    def _allowed(self):
        """只接受发给本机地址的请求，并拒绝来自其他网站的跨站请求。"""
        host = (self.headers.get("Host") or "").lower()
        if host not in self.server.allowed_hosts:
            return False
        origin = self.headers.get("Origin")
        if origin and origin.lower() not in self.server.allowed_origins:
            return False
        return True

    def _send(self, status, body, ctype, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status=200):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _static(self, name):
        if not STATIC_NAME.match(name or ""):
            return self._json({"error": "not_found"}, 404)
        full = os.path.join(WEB_DIR, name)
        if not os.path.isfile(full):
            return self._json({"error": "not_found"}, 404)
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as fh:
            self._send(200, fh.read(), ctype)

    # ------------------------------------------------------------ GET
    def do_GET(self):
        if not self._allowed():
            return self._json({"error": "forbidden"}, 403)
        url = urlparse(self.path)
        route = url.path
        if route in ("/", "/index.html"):
            return self._static("index.html")
        if route.startswith("/static/"):
            return self._static(route[len("/static/"):])
        if route == "/api/events":
            return self._events()
        if route == "/api/ping":
            # 启动时用来判断「是不是已经有一个圆桌在管这份数据了」
            return self._json({"app": "roundtable", "version": __version__,
                               "data": self.app.store.rooms_dir})
        if route == "/api/state":
            with self.app.bus.lock:
                state = self.app.snapshot()
            return self._json(state)
        if route == "/api/file":
            rel = (parse_qs(url.query).get("path") or [""])[0]
            data = self.app.read_file(rel)
            if data is None:
                return self._json({"error": "not_found"}, 404)
            return self._json(data)
        return self._json({"error": "not_found"}, 404)

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        sub = self.app.bus.subscribe(self.app.snapshot)
        try:
            while not self.server.stopping.is_set():
                try:
                    payloads = [sub.get(timeout=15)]
                except queue.Empty:
                    if sub.dead:
                        break
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                while len(payloads) < 200:          # 攒一小批再发，流式输出时省很多系统调用
                    try:
                        payloads.append(sub.get_nowait())
                    except queue.Empty:
                        break
                chunk = b"".join(b"data: " + p.encode("utf-8") + b"\n\n" for p in payloads)
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionError, OSError):
            pass
        finally:
            self.app.bus.unsubscribe(sub)

    # ------------------------------------------------------------ POST
    def do_POST(self):
        if not self._allowed():
            return self._json({"error": "forbidden"}, 403)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return self._json({"error": "unsupported_media_type"}, 415)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY:
            return self._json({"error": "too_large"}, 413)
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except ValueError:
            return self._json({"error": "bad_json"}, 400)
        if not isinstance(body, dict):
            return self._json({"error": "bad_json"}, 400)

        app = self.app
        route = urlparse(self.path).path
        if route == "/api/send":
            res = app.orch.submit(body.get("text"), str(body.get("mode") or "discuss"),
                                  {"rounds": body.get("rounds"), "lead": body.get("lead")})
        elif route == "/api/stop":
            res = app.orch.stop()
        elif route == "/api/skip":
            res = app.orch.skip(str(body.get("turn") or ""))
        elif route == "/api/action":
            res = app.orch.action(body.get("action"), {"lead": body.get("agent")})
        elif route == "/api/room/new":
            res = app.new_room()
        elif route == "/api/room/open":
            res = app.open_room(body.get("id"))
        elif route == "/api/agent":
            res = app.update_agent(body.get("key"), body)
        elif route == "/api/check":
            res = app.recheck()
        elif route == "/api/reveal":
            res = app.reveal(body.get("path"))
        else:
            return self._json({"error": "not_found"}, 404)
        self._json(res, 200 if res.get("ok") else 400)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, app):
        ThreadingHTTPServer.__init__(self, address, Handler)
        self.app = app
        port = self.server_address[1]
        self.allowed_hosts = {"127.0.0.1:%d" % port, "localhost:%d" % port}
        self.allowed_origins = {"http://" + host for host in self.allowed_hosts}
        self.stopping = threading.Event()


def make_server(app, port, tries=20):
    """绑定到 127.0.0.1；端口被占用时顺延尝试后面的端口。"""
    last = None
    for candidate in range(port, port + tries):
        try:
            return Server(("127.0.0.1", candidate), app)
        except OSError as exc:
            last = exc
    raise last
