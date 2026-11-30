# -*- coding: utf-8 -*-
"""启动入口：python3 -m roundtable（或项目根目录下的 python3 run.py）"""
import argparse
import http.client
import json
import os
import signal
import sys
import threading
import webbrowser

from . import __version__, config
from .agents import proc
from .server import App, make_server


def find_running(rooms_dir, marker):
    """如果已经有一个圆桌服务在管同一份数据，返回它的端口。

    两个服务同时读写同一批房间会互相踩踏，所以再次启动时直接复用已有的那个。
    """
    try:
        with open(marker, "r", encoding="utf-8") as fh:
            port = int(json.load(fh)["port"])
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request("GET", "/api/ping")
        resp = conn.getresponse()
        info = json.loads(resp.read().decode("utf-8"))
        conn.close()
    except Exception:
        return None
    if resp.status == 200 and info.get("app") == "roundtable" and info.get("data") == rooms_dir:
        return port
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python3 run.py",
        description="圆桌：让 Claude、GPT、Gemini 在同一个对话里直接交流、协作。")
    parser.add_argument("--port", type=int, help="监听端口（默认 8765，被占用时自动顺延）")
    parser.add_argument("--no-open", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--mock", action="store_true",
                        help="用模拟模型运行：不调用任何真实模型、不消耗额度，用来看界面")
    args = parser.parse_args(argv)

    cfg = config.load()
    if args.mock:
        data_dir = os.path.join(config.DATA_DIR, "_mock")
        workspace_dir = os.path.join(config.WORKSPACE_DIR, "_mock")
    else:
        data_dir, workspace_dir = config.DATA_DIR, config.WORKSPACE_DIR
    marker = os.path.join(data_dir, "server.json")

    running = find_running(os.path.join(data_dir, "rooms"), marker)
    if running:
        url = "http://127.0.0.1:%d/" % running
        print("圆桌已经在运行： %s" % url)
        if not args.no_open:
            webbrowser.open(url)
        return

    app = App(cfg, mock=args.mock, data_dir=data_dir, workspace_dir=workspace_dir,
              config_path=None if args.mock else config.CONFIG_PATH)
    server = make_server(app, args.port or int(cfg.get("port") or 8765))
    port = server.server_address[1]
    url = "http://127.0.0.1:%d/" % port
    with open(marker, "w", encoding="utf-8") as fh:
        json.dump({"port": port, "pid": os.getpid()}, fh)
    app.start_checks()

    print("圆桌 Roundtable %s%s" % (__version__, "（模拟模式）" if args.mock else ""))
    print("  打开： %s" % url)
    print("  退出： Ctrl+C")
    sys.stdout.flush()

    def on_term(signum, frame):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, on_term)
    if not args.no_open:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在退出…")
    finally:
        server.stopping.set()
        app.orch.stop()
        proc.kill_all()
        server.server_close()
        try:
            os.remove(marker)
        except OSError:
            pass


if __name__ == "__main__":
    main()
