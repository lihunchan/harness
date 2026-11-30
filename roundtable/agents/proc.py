# -*- coding: utf-8 -*-
"""子进程工具：启动命令行、逐行读取它的 JSON 事件流，支持中途取消和超时。"""
import collections
import os
import signal
import subprocess
import threading
import time

# 从访达双击启动时 PATH 很短，这里把常见的安装位置补上
EXTRA_PATH = [
    os.path.expanduser("~/.local/bin"),
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/usr/bin",
    "/bin",
    "/usr/sbin",
    "/sbin",
]

_live = set()
_live_lock = threading.Lock()


def search_path():
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    for extra in EXTRA_PATH:
        if extra not in parts:
            parts.append(extra)
    return os.pathsep.join(parts)


def child_env(drop_prefixes=(), drop_names=(), keep=()):
    """给子进程准备环境变量：去掉会干扰它的变量，补全 PATH。"""
    env = dict(os.environ)
    for name in list(env):
        if name in keep:
            continue
        if name in drop_names or any(name.startswith(p) for p in drop_prefixes):
            del env[name]
    env["PATH"] = search_path()
    env.setdefault("LANG", "en_US.UTF-8")
    env.setdefault("TERM", "dumb")
    env["NO_COLOR"] = "1"
    return env


def quick(argv, env=None, timeout=25, cwd=None):
    """跑一个很快结束的命令（查版本、查登录状态），返回 (退出码, stdout, stderr)。"""
    try:
        done = subprocess.run(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, cwd=cwd, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"
    except OSError as exc:
        return -1, "", str(exc)
    return (done.returncode,
            done.stdout.decode("utf-8", "replace"),
            done.stderr.decode("utf-8", "replace"))


def _terminate(proc, grace=3.0):
    # start_new_session=True 让子进程自成一个进程组，这里整组结束，不留孤儿进程
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass


def kill_all():
    """服务退出时调用：结束所有还在跑的模型进程。"""
    with _live_lock:
        procs = list(_live)
    for proc in procs:
        _terminate(proc, grace=1.0)


class ProcResult(object):
    def __init__(self, returncode, stderr, timed_out=False, cancelled=False, spawn_error=None):
        self.returncode = returncode
        self.stderr = stderr
        self.timed_out = timed_out
        self.cancelled = cancelled
        self.spawn_error = spawn_error

    def stderr_tail(self, limit=500):
        lines = [l.strip() for l in (self.stderr or "").splitlines() if l.strip()]
        text = "\n".join(lines[-6:])
        return text[-limit:]


def run_process(argv, stdin_text, cwd, env, on_line, cancel=None, timeout=None):
    """启动命令行，把 stdin_text 喂给它，stdout 每来一行就回调 on_line(str)。"""
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=cwd, env=env, start_new_session=True,
        )
    except OSError as exc:
        return ProcResult(-1, "", spawn_error=str(exc))

    with _live_lock:
        _live.add(proc)
    stderr_lines = collections.deque(maxlen=80)
    flags = {"timed_out": False, "cancelled": False}
    finished = threading.Event()

    def feed():
        try:
            if stdin_text:
                proc.stdin.write(stdin_text.encode("utf-8"))
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass

    def drain():
        try:
            for raw in iter(proc.stderr.readline, b""):
                stderr_lines.append(raw.decode("utf-8", "replace").rstrip("\n"))
        except (OSError, ValueError):
            pass

    def watchdog():
        deadline = (time.time() + timeout) if timeout else None
        while not finished.wait(0.15):
            if cancel is not None and cancel.is_set():
                flags["cancelled"] = True
                break
            if deadline is not None and time.time() > deadline:
                flags["timed_out"] = True
                break
        else:
            return
        _terminate(proc)

    workers = [threading.Thread(target=fn, daemon=True) for fn in (feed, drain, watchdog)]
    for worker in workers:
        worker.start()

    try:
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                on_line(line)
            except Exception as exc:  # 解析某一行出错不应该中断整轮
                stderr_lines.append("[harness] 解析输出时出错：%r" % (exc,))
    finally:
        returncode = proc.wait()
        finished.set()
        for worker in workers:
            worker.join(timeout=2.0)
        with _live_lock:
            _live.discard(proc)

    return ProcResult(returncode, "\n".join(stderr_lines),
                      timed_out=flags["timed_out"], cancelled=flags["cancelled"])
