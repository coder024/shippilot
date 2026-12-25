"""Vector + keyword stores.

Both implementations expose the same two retrieval legs, which the engine fuses:
  * `search_vector`  - semantic similarity (cosine)
  * `search_keyword` - exact-term relevance (BM25 in memory, ts_rank_cd in Postgres)
Every query is filtered by team_id, so one team can never retrieve another team's code.
"""

from __future__ import annotations

import math
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from app.algorithms.hnsw import HNSWIndex
from app.context.embeddings import tokenize


@dataclass
class StoredChunk:
    id: str
    team_id: str
    repo_id: str
    path: str
    kind: str
    symbol: str | None
    start_line: int
    end_line: int
    content: str
    embedding: list[float] = field(repr=False)


@dataclass
class Hit:
    chunk: StoredChunk
    score: float


class VectorStore(Protocol):
    def upsert(self, chunks: list[StoredChunk]) -> None: ...
    def delete_paths(self, repo_id: str, paths: list[str]) -> None: ...
    def delete_repo(self, repo_id: str) -> None: ...
    def search_vector(self, team_id: str, repo_id: str | None, vec: list[float], k: int) -> list[Hit]: ...
    def search_keyword(self, team_id: str, repo_id: str | None, query: str, k: int) -> list[Hit]: ...
    def count(self, repo_id: str | None = None) -> int: ...


class MemoryVectorStore:
    """In-process store for dev, tests and CI. Thread-safe; numpy for the cosine scan."""

    K1, B = 1.5, 0.75

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._chunks: dict[str, StoredChunk] = {}
        self._tf: dict[str, Counter[str]] = {}
        self._df: Counter[str] = Counter()

    def upsert(self, chunks: list[StoredChunk]) -> None:
        with self._lock:
            for c in chunks:
                self._remove(c.id)
                self._chunks[c.id] = c
                tf = Counter(tokenize(c.content + " " + c.path))
                self._tf[c.id] = tf
                self._df.update(tf.keys())

    def _remove(self, cid: str) -> None:
        if cid in self._chunks:
            self._df.subtract(self._tf[cid].keys())
            del self._chunks[cid], self._tf[cid]

    def delete_paths(self, repo_id: str, paths: list[str]) -> None:
        targets = set(paths)
        with self._lock:
            for cid in [c.id for c in self._chunks.values() if c.repo_id == repo_id and c.path in targets]:
                self._remove(cid)

    def delete_repo(self, repo_id: str) -> None:
        with self._lock:
            for cid in [c.id for c in self._chunks.values() if c.repo_id == repo_id]:
                self._remove(cid)

    def _scope(self, team_id: str, repo_id: str | None) -> list[StoredChunk]:
        return [c for c in self._chunks.values() if c.team_id == team_id and (repo_id is None or c.repo_id == repo_id)]

    def search_vector(self, team_id: str, repo_id: str | None, vec: list[float], k: int) -> list[Hit]:
        with self._lock:
            scope = self._scope(team_id, repo_id)
            if not scope:
                return []
            mat = np.asarray([c.embedding for c in scope], dtype=np.float32)
            q = np.asarray(vec, dtype=np.float32)
            sims = mat @ q / (np.linalg.norm(mat, axis=1) * (np.linalg.norm(q) or 1.0) + 1e-9)
            top = np.argsort(-sims)[:k]
            return [Hit(scope[i], float(sims[i])) for i in top]

    def search_keyword(self, team_id: str, repo_id: str | None, query: str, k: int) -> list[Hit]:
        q_terms = set(tokenize(query))
        with self._lock:
            scope = self._scope(team_id, repo_id)
            if not scope or not q_terms:
                return []
            n = len(self._chunks)
            avg_len = sum(sum(self._tf[c.id].values()) for c in scope) / len(scope)
            scores: dict[str, float] = defaultdict(float)
            for c in scope:
                tf = self._tf[c.id]
                dl = sum(tf.values())
                for t in q_terms:
                    f = tf.get(t, 0)
                    if not f:
                        continue
                    idf = math.log(1 + (n - self._df[t] + 0.5) / (self._df[t] + 0.5))
                    scores[c.id] += idf * f * (self.K1 + 1) / (f + self.K1 * (1 - self.B + self.B * dl / avg_len))
            ranked = sorted(scores.items(), key=lambda kv: -kv[1])[:k]
            return [Hit(self._chunks[cid], s) for cid, s in ranked]

    def count(self, repo_id: str | None = None) -> int:
        return sum(1 for c in self._chunks.values() if repo_id is None or c.repo_id == repo_id)


class HnswVectorStore(MemoryVectorStore):
    """MemoryVectorStore with the vector leg served by our own HNSW index, one index per team.

    A separate index per team makes isolation structural: a search cannot even visit another team's vectors.
    """

    def __init__(self, dim: int, exact_below: int = 0) -> None:
        super().__init__()
        self.dim, self.exact_below = dim, exact_below
        self._indexes: dict[str, HNSWIndex] = {}

    def upsert(self, chunks: list[StoredChunk]) -> None:
        with self._lock:
            super().upsert(chunks)
            for c in chunks:
                self._indexes.setdefault(c.team_id, HNSWIndex(self.dim)).add(c.id, c.embedding)

    def _remove(self, cid: str) -> None:
        if cid in self._chunks:
            self._indexes[self._chunks[cid].team_id].remove(cid)
        super()._remove(cid)

    def search_vector(self, team_id: str, repo_id: str | None, vec: list[float], k: int) -> list[Hit]:
        with self._lock:
            index = self._indexes.get(team_id)
            if index is None or len(index) < self.exact_below:
                return super().search_vector(team_id, repo_id, vec, k)
            accept = None if repo_id is None else lambda cid: self._chunks[cid].repo_id == repo_id
            return [Hit(self._chunks[cid], score) for cid, score in index.search(vec, k, accept=accept)]


class PgVectorStore:
    """Postgres + pgvector. HNSW index for vectors, GIN index on a generated tsvector for keywords."""

    def __init__(self, engine, dim: int) -> None:  # engine: sqlalchemy.Engine
        from sqlalchemy import text

        self.engine, self.dim, self._text = engine, dim, text
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            conn.execute(
                text(f"""
                CREATE TABLE IF NOT EXISTS chunk_embeddings (
                    id text PRIMARY KEY, team_id text NOT NULL, repo_id text NOT NULL,
                    path text NOT NULL, kind text NOT NULL, symbol text,
                    start_line int NOT NULL, end_line int NOT NULL, content text NOT NULL,
                    embedding vector({dim}) NOT NULL,
                    tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', path || ' ' || content)) STORED
                )""")
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ce_hnsw ON chunk_embeddings USING hnsw (embedding vector_cosine_ops)")
            )
            conn.execute(text("CREATE INDEX IF NOT EXISTS ce_tsv ON chunk_embeddings USING gin (tsv)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ce_scope ON chunk_embeddings (team_id, repo_id)"))

    @staticmethod
    def _vec_literal(vec: list[float]) -> str:
        return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"

    def upsert(self, chunks: list[StoredChunk]) -> None:
        if not chunks:
            return
        sql = self._text("""
            INSERT INTO chunk_embeddings (id, team_id, repo_id, path, kind, symbol, start_line, end_line,
                                          content, embedding)
            VALUES (:id, :team_id, :repo_id, :path, :kind, :symbol, :start_line, :end_line, :content,
                    CAST(:embedding AS vector))
            ON CONFLICT (id) DO UPDATE SET content = EXCLUDED.content, embedding = EXCLUDED.embedding,
                start_line = EXCLUDED.start_line, end_line = EXCLUDED.end_line""")
        with self.engine.begin() as conn:
            conn.execute(sql, [{**c.__dict__, "embedding": self._vec_literal(c.embedding)} for c in chunks])

    def delete_paths(self, repo_id: str, paths: list[str]) -> None:
        with self.engine.begin() as conn:
            for p in paths:
                conn.execute(
                    self._text("DELETE FROM chunk_embeddings WHERE repo_id=:r AND path=:p"), {"r": repo_id, "p": p}
                )

    def delete_repo(self, repo_id: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(self._text("DELETE FROM chunk_embeddings WHERE repo_id=:r"), {"r": repo_id})

    def _rows_to_hits(self, rows) -> list[Hit]:
        return [
            Hit(
                StoredChunk(
                    r.id, r.team_id, r.repo_id, r.path, r.kind, r.symbol, r.start_line, r.end_line, r.content, []
                ),
                float(r.score),
            )
            for r in rows
        ]

    def search_vector(self, team_id: str, repo_id: str | None, vec: list[float], k: int) -> list[Hit]:
        sql = self._text("""
            SELECT *, 1 - (embedding <=> CAST(:v AS vector)) AS score FROM chunk_embeddings
            WHERE team_id = :t AND (CAST(:r AS text) IS NULL OR repo_id = :r)
            ORDER BY embedding <=> CAST(:v AS vector) LIMIT :k""")
        with self.engine.connect() as conn:
            rows = conn.execute(sql, {"v": self._vec_literal(vec), "t": team_id, "r": repo_id, "k": k})
            return self._rows_to_hits(rows)

    def search_keyword(self, team_id: str, repo_id: str | None, query: str, k: int) -> list[Hit]:
        terms = " | ".join(sorted(set(tokenize(query)))) or "''"
        sql = self._text("""
            SELECT *, ts_rank_cd(tsv, to_tsquery('simple', :q)) AS score FROM chunk_embeddings
            WHERE team_id = :t AND (CAST(:r AS text) IS NULL OR repo_id = :r)
              AND tsv @@ to_tsquery('simple', :q)
            ORDER BY score DESC LIMIT :k""")
        with self.engine.connect() as conn:
            return self._rows_to_hits(conn.execute(sql, {"q": terms, "t": team_id, "r": repo_id, "k": k}))

    def count(self, repo_id: str | None = None) -> int:
        sql = "SELECT count(*) FROM chunk_embeddings" + (" WHERE repo_id = :r" if repo_id else "")
        with self.engine.connect() as conn:
            return int(conn.execute(self._text(sql), {"r": repo_id}).scalar_one())
