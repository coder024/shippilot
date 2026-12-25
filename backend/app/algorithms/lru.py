"""LRU cache with TTL: hash map for O(1) lookup + doubly linked list for O(1) recency updates.

`OrderedDict` would do; writing the list out keeps eviction and expiry explicit. Thread-safe.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable


class _Node[K, V]:
    __slots__ = ("key", "value", "expires", "prev", "next")

    def __init__(self, key: K | None = None, value: V | None = None, expires: float = 0.0) -> None:
        self.key, self.value, self.expires = key, value, expires
        self.prev: _Node[K, V] = self
        self.next: _Node[K, V] = self


class LRUCache[K, V]:
    def __init__(self, capacity: int, ttl_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self.capacity, self.ttl, self._clock = capacity, ttl_seconds, clock
        self._map: dict[K, _Node[K, V]] = {}
        self._root: _Node[K, V] = _Node()  # sentinel: root.next is newest, root.prev is oldest
        self._lock = threading.Lock()
        self.hits = self.misses = 0

    def __len__(self) -> int:
        return len(self._map)

    def get(self, key: K) -> V | None:
        with self._lock:
            node = self._map.get(key)
            if node is not None and node.expires <= self._clock():
                self._drop(node)
                node = None
            if node is None:
                self.misses += 1
                return None
            self.hits += 1
            self._unlink(node)
            self._push_front(node)
            return node.value

    def put(self, key: K, value: V) -> None:
        with self._lock:
            old = self._map.get(key)
            if old is not None:
                self._drop(old)
            node: _Node[K, V] = _Node(key, value, self._clock() + self.ttl)
            self._map[key] = node
            self._push_front(node)
            if len(self._map) > self.capacity:
                self._drop(self._root.prev)

    def _drop(self, node: _Node[K, V]) -> None:
        self._unlink(node)
        del self._map[node.key]  # type: ignore[arg-type]

    @staticmethod
    def _unlink(node: _Node[K, V]) -> None:
        node.prev.next, node.next.prev = node.next, node.prev

    def _push_front(self, node: _Node[K, V]) -> None:
        node.prev, node.next = self._root, self._root.next
        self._root.next.prev = node
        self._root.next = node
