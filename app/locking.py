"""按台账（session）粒度的写串行化。

追加/更正一笔记录的关键区是：

    读取当前笔序 -> 构造"入账后的整串" -> 从头复核 -> 分配笔号 -> 写 SQLite

旧实现里这几步没有跨请求互斥：两个并发追加可能读到同一份旧笔数，各自算出
同一个 ``seq``，随后在 ``UNIQUE(session_id, seq)`` 上撞约束，抛出未处理的
``sqlite3.IntegrityError``（HTTP 500）；或者其中一笔拿旧串复核，报出与
实际入账顺序不符的 409。

这里为每本台账维护一把 ``threading.Lock``，把同一台账的写关键区串行化；
不同台账使用不同的锁，因此一本台账在复核/写入时，其他台账的追加不受阻塞。

部署形态为单个 uvicorn 进程（见 Dockerfile / docker-compose.yml，未开
``--workers``），线程锁足以覆盖全部 API 请求；``main.py`` 的追加路径还对
SQLite 唯一约束冲突做了重读重核兜底，防止同库被进程外写入者改动。
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator


class SessionWriteLocks:
    """``session_id -> Lock`` 的注册表，懒创建、线程安全。"""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[int, threading.Lock] = {}

    def get(self, session_id: int) -> threading.Lock:
        """返回某本台账专用的写锁（同一 id 永远拿到同一把）。"""
        with self._guard:
            lock = self._locks.get(session_id)
            if lock is None:
                lock = threading.Lock()
                self._locks[session_id] = lock
            return lock

    @contextmanager
    def serialize(self, session_id: int) -> Iterator[None]:
        """串行化某本台账的一次"读-复核-写"关键区。"""
        lock = self.get(session_id)
        with lock:
            yield


# 进程级单例：FastAPI 同步路由运行在 anyio 线程池中，共享这一份注册表。
write_locks = SessionWriteLocks()
