"""HNSW: approximate nearest-neighbour search on a layered proximity graph (Malkov & Yashunin, 2016).

Think of a skip list generalised to vectors. Upper layers are sparse and cross the space in long hops;
layer 0 holds every point. A search descends greedily, then explores layer 0 with a beam of width `ef`.

  insert   ~O(log n * ef_construction * M) distance computations (expected, empirical)
  search   ~O(log n + ef * M)
  memory   O(n * (dim + M))

Design choices:
  * Vectors are normalised once, so cosine similarity is a dot product.
  * Neighbours are picked with the paper's diversity heuristic, which keeps links between clusters.
  * Deletes are tombstones: a deleted node still routes traffic but is never returned. The graph is rebuilt
    once tombstones exceed a third of the nodes.
  * Filters are applied while traversing, not after, so a filtered query still fills its k results.
Not thread-safe by itself; HnswVectorStore holds the lock.
"""

from __future__ import annotations

import heapq
import math
import random
from collections.abc import Callable, Sequence

import numpy as np

REBUILD_RATIO = 1 / 3


class HNSWIndex:
    def __init__(self, dim: int, m: int = 16, ef_construction: int = 100, seed: int = 7) -> None:
        if dim < 1 or m < 2:
            raise ValueError("dim must be >= 1 and m >= 2")
        self.dim, self.m, self.ef_construction, self._seed = dim, m, ef_construction, seed
        self.distance_computations = 0
        self._reset()

    def _reset(self) -> None:
        self._rng = random.Random(self._seed)
        self._vecs = np.zeros((64, self.dim), dtype=np.float32)
        self._keys: list[str] = []
        self._links: list[list[list[int]]] = []  # node -> layer -> neighbours
        self._node_of: dict[str, int] = {}
        self._dead: set[int] = set()
        self._entry = -1

    def __len__(self) -> int:
        return len(self._node_of)

    def __contains__(self, key: str) -> bool:
        return key in self._node_of

    # ---------- public ----------
    def add(self, key: str, vector: Sequence[float] | np.ndarray) -> None:
        """Insert, or replace if the key exists."""
        v = self._normalise(vector)
        self.remove(key)
        node = len(self._keys)
        if node == len(self._vecs):  # amortised O(1) growth
            self._vecs = np.vstack([self._vecs, np.zeros_like(self._vecs)])
        self._vecs[node] = v
        # Geometric layer assignment: P(layer >= l) = m^-l, exactly like a skip list's coin flips.
        level = int(-math.log(1.0 - self._rng.random()) / math.log(self.m))
        self._keys.append(key)
        self._links.append([[] for _ in range(level + 1)])
        self._node_of[key] = node
        if self._entry < 0:
            self._entry = node
            return
        top = len(self._links[self._entry]) - 1
        entry = self._descend(v, self._entry, top, level)
        entries = [entry]
        for layer in range(min(level, top), -1, -1):
            found = self._search_layer(v, entries, self.ef_construction, layer)
            chosen = self._select(found, self.m)
            self._links[node][layer] = chosen
            cap = self.m * 2 if layer == 0 else self.m
            for other in chosen:
                links = self._links[other][layer]
                links.append(node)
                if len(links) > cap:
                    dists = self._distances(self._vecs[other], links)
                    self._links[other][layer] = self._select(sorted(zip(dists, links, strict=True)), cap)
            entries = [n for _, n in found]
        if level > top:
            self._entry = node

    def remove(self, key: str) -> bool:
        node = self._node_of.pop(key, None)
        if node is None:
            return False
        self._dead.add(node)
        if len(self._dead) > 32 and len(self._dead) > len(self._keys) * REBUILD_RATIO:
            self._rebuild()
        return True

    def search(
        self, vector: Sequence[float] | np.ndarray, k: int, ef: int = 64, accept: Callable[[str], bool] | None = None
    ) -> list[tuple[str, float]]:
        """The k most similar keys as (key, cosine similarity), best first."""
        if k < 1 or not self._node_of:
            return []
        q = self._normalise(vector)
        entry = self._descend(q, self._entry, len(self._links[self._entry]) - 1, 0)

        def ok(node: int) -> bool:
            return node not in self._dead and (accept is None or accept(self._keys[node]))

        found = self._search_layer(q, [entry], max(ef, k), 0, ok)
        return [(self._keys[n], 1.0 - d) for d, n in found[:k]]

    # ---------- internals ----------
    def _normalise(self, vector: Sequence[float] | np.ndarray) -> np.ndarray:
        v = np.asarray(vector, dtype=np.float32)
        if v.shape != (self.dim,):
            raise ValueError(f"expected a vector of length {self.dim}, got shape {v.shape}")
        return v / (float(np.linalg.norm(v)) or 1.0)

    def _distances(self, q: np.ndarray, nodes: list[int]) -> list[float]:
        self.distance_computations += len(nodes)
        return (1.0 - self._vecs[nodes] @ q).tolist()

    def _descend(self, q: np.ndarray, entry: int, top: int, target: int) -> int:
        """Greedy walk from layer `top` down to just above `target`."""
        best = self._distances(q, [entry])[0]
        for layer in range(top, target, -1):
            improved = True
            while improved:
                improved = False
                neighbours = self._links[entry][layer]
                for d, n in zip(self._distances(q, neighbours), neighbours, strict=True) if neighbours else ():
                    if d < best:
                        best, entry, improved = d, n, True
        return entry

    def _search_layer(
        self, q: np.ndarray, entries: list[int], ef: int, layer: int, ok: Callable[[int], bool] | None = None
    ) -> list[tuple[float, int]]:
        """Beam search. A min-heap yields the next node to expand; a max-heap keeps the best `ef` results."""
        visited = set(entries)
        frontier = list(zip(self._distances(q, entries), entries, strict=True))
        heapq.heapify(frontier)
        best = [(-d, n) for d, n in frontier if ok is None or ok(n)]
        heapq.heapify(best)
        while len(best) > ef:
            heapq.heappop(best)
        while frontier:
            d, node = heapq.heappop(frontier)
            if len(best) == ef and d > -best[0][0]:
                break  # everything left is further away than the worst result we hold
            fresh = [n for n in self._links[node][layer] if n not in visited]
            if not fresh:
                continue
            visited.update(fresh)
            for dn, n in zip(self._distances(q, fresh), fresh, strict=True):
                if len(best) == ef and dn >= -best[0][0]:
                    continue
                heapq.heappush(frontier, (dn, n))
                if ok is None or ok(n):
                    heapq.heappush(best, (-dn, n))
                    if len(best) > ef:
                        heapq.heappop(best)
        return sorted((-nd, n) for nd, n in best)

    def _select(self, candidates: list[tuple[float, int]], limit: int) -> list[int]:
        """Take a candidate only if it is closer to the query than to every neighbour already chosen."""
        chosen: list[int] = []
        skipped: list[int] = []
        for d, n in candidates:
            if len(chosen) == limit:
                break
            if not chosen or min(self._distances(self._vecs[n], chosen)) > d:
                chosen.append(n)
            else:
                skipped.append(n)
        return chosen + skipped[: limit - len(chosen)]

    def _rebuild(self) -> None:
        live = [(k, self._vecs[n].copy()) for k, n in self._node_of.items()]
        self._reset()
        for k, v in live:
            self.add(k, v)
