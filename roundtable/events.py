# -*- coding: utf-8 -*-
"""事件总线：把状态变化推给所有打开着的网页（Server-Sent Events）。

约定：凡是「改状态 + 发事件」都在 `bus.lock` 里一起做；订阅时也在同一把锁里先取
全量快照再入队。这样每个订阅者看到的都是「一份快照 + 之后的增量」，不会漏也不会重。
"""
import json
import queue
import threading


class EventBus(object):
    def __init__(self):
        self.lock = threading.RLock()
        self._subs = []
        self._seq = 0

    def publish(self, _event_type, **data):
        with self.lock:
            self._seq += 1
            data["type"] = _event_type
            data["seq"] = self._seq
            payload = json.dumps(data, ensure_ascii=False)
            for sub in list(self._subs):
                try:
                    sub.put_nowait(payload)
                except queue.Full:
                    # 这个页面太久没读了：标记失效，它重连后会拿到新的快照
                    sub.dead = True
                    self._subs.remove(sub)

    def subscribe(self, snapshot_fn):
        with self.lock:
            sub = queue.Queue(maxsize=20000)
            sub.dead = False
            self._seq += 1
            first = {"type": "snapshot", "seq": self._seq, "state": snapshot_fn()}
            sub.put_nowait(json.dumps(first, ensure_ascii=False))
            self._subs.append(sub)
            return sub

    def unsubscribe(self, sub):
        with self.lock:
            if sub in self._subs:
                self._subs.remove(sub)
