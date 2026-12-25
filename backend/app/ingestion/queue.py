"""Job queue. `inline` runs jobs in-process (dev/tests); `redis` pushes them to workers.

The Redis queue is deliberately small: a list per queue, a processing list (BLMOVE) plus a lease per job for
at-least-once delivery even when a worker dies, and retries with a dead-letter list. In production you might
swap in SQS or Celery behind the same `enqueue` interface.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any, Protocol

from app.config import get_settings

log = logging.getLogger("shippilot.queue")
MAX_ATTEMPTS = 3


class TaskQueue(Protocol):
    def enqueue(self, job: str, payload: dict[str, Any]) -> str: ...


class InlineQueue:
    def enqueue(self, job: str, payload: dict[str, Any]) -> str:
        from app.ingestion.jobs import JOBS

        JOBS[job](payload)
        return uuid.uuid4().hex


class RedisQueue:
    POLL_SECONDS = 5
    LEASE_SECONDS = 15 * 60  # must exceed the longest job

    def __init__(self, url: str, name: str = "shippilot:jobs") -> None:
        import redis

        # The socket timeout must outlast the blocking poll, or every idle poll looks like a dead connection.
        # redis-py types every reply as bytes | str | ...; decode_responses=True makes them str.
        self.r: Any = redis.Redis.from_url(
            url, decode_responses=True, socket_timeout=self.POLL_SECONDS + 10, health_check_interval=30
        )
        self.name, self.processing, self.dead = name, f"{name}:processing", f"{name}:dead"
        self.leases = f"{name}:leases"

    def enqueue(self, job: str, payload: dict[str, Any]) -> str:
        jid = uuid.uuid4().hex
        self.r.lpush(self.name, json.dumps({"id": jid, "job": job, "payload": payload, "attempts": 0}))
        return jid

    def work_forever(self) -> None:
        import redis

        log.info("worker listening on %s", self.name)
        backoff = 1.0
        while True:
            try:
                self.work_once(self.POLL_SECONDS)
                backoff = 1.0
            except (redis.ConnectionError, redis.TimeoutError):
                log.warning("redis unavailable, retrying in %.0fs", backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 30)

    def work_once(self, poll_seconds: float) -> bool:
        """Recover expired jobs, then take and run at most one. Returns whether a job ran."""
        from app.ingestion.jobs import JOBS

        self.reap()
        raw = self.r.blmove(self.name, self.processing, poll_seconds, "RIGHT", "LEFT")
        if raw is None:
            return False
        self.r.zadd(self.leases, {raw: time.time() + self.LEASE_SECONDS})
        msg = json.loads(raw)
        started = time.perf_counter()
        try:
            result = JOBS[msg["job"]](msg["payload"])
        except Exception:  # noqa: BLE001
            log.exception("job %s failed", msg["id"])
            self._retry(raw)
            return True
        self._settle(raw)
        ms = (time.perf_counter() - started) * 1000
        log.info("job %s %s ok in %.0fms: %s", msg["job"], msg["id"], ms, result)
        return True

    def reap(self) -> int:
        """Put back jobs whose worker died: still in `processing`, but the lease has run out."""
        now = time.time()
        for raw in self.r.lrange(self.processing, 0, -1):
            # A worker can die between BLMOVE and ZADD; give such a job a lease so it expires like any other.
            self.r.zadd(self.leases, {raw: now + self.LEASE_SECONDS}, nx=True)
        expired = self.r.zrangebyscore(self.leases, 0, now)
        # ZREM returns 1 for exactly one caller, so two workers never requeue the same job.
        won = [raw for raw in expired if self.r.zrem(self.leases, raw)]
        for raw in won:
            log.warning("lease expired, requeueing %s", json.loads(raw)["id"])
            self._retry(raw)
        return len(won)

    def _retry(self, raw: str) -> None:
        msg = json.loads(raw)
        msg["attempts"] += 1
        self._settle(raw, push_to=self.dead if msg["attempts"] >= MAX_ATTEMPTS else self.name, message=msg)

    def _settle(self, raw: str, push_to: str | None = None, message: dict | None = None) -> None:
        with self.r.pipeline(transaction=True) as tx:  # MULTI/EXEC: never lost and never in two lists
            if push_to:
                tx.lpush(push_to, json.dumps(message))
            tx.lrem(self.processing, 1, raw)
            tx.zrem(self.leases, raw)
            tx.execute()


_queue: TaskQueue | None = None


def get_queue() -> TaskQueue:
    global _queue
    if _queue is None:
        s = get_settings()
        _queue = RedisQueue(s.redis_url) if s.queue_backend == "redis" else InlineQueue()
    return _queue
