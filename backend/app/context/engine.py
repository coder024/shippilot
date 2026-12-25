"""The context engine: ingest sources into chunks, then answer queries with hybrid retrieval.

Retrieval pipeline:
  1. vector search (top 20)       - finds semantically similar code even with different words
  2. keyword search (top 20)      - finds exact identifiers, error codes, file names
  3. reciprocal rank fusion       - merges both lists without having to calibrate their scores
  4. rerank                       - boosts chunks that contain the query's rarest identifiers / paths
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.algorithms.import_graph import ImportGraph, extract_imports
from app.algorithms.lru import LRUCache
from app.config import get_settings
from app.context.chunking import RawChunk, chunk_file
from app.context.embeddings import Embedder, get_embedder, tokenize
from app.context.store import Hit, HnswVectorStore, MemoryVectorStore, PgVectorStore, StoredChunk, VectorStore
from app.models import Chunk, ImportSpec, Repository

RRF_K = 60
_PATHLIKE = re.compile(r"[\w/.-]+\.(?:py|tsx?|jsx?|md)")


@dataclass
class SearchResult:
    chunk_id: str
    path: str
    symbol: str | None
    kind: str
    start_line: int
    end_line: int
    score: float
    content: str

    def to_dict(self, max_chars: int = 1500) -> dict:
        d = self.__dict__.copy()
        d["content"] = self.content[:max_chars]
        d["score"] = round(self.score, 4)
        return d


def reciprocal_rank_fusion(*ranked_lists: list[Hit], k: int = RRF_K) -> dict[str, tuple[StoredChunk, float]]:
    fused: dict[str, tuple[StoredChunk, float]] = {}
    for hits in ranked_lists:
        for rank, h in enumerate(hits):
            prev = fused.get(h.chunk.id, (h.chunk, 0.0))[1]
            fused[h.chunk.id] = (h.chunk, prev + 1.0 / (k + rank + 1))
    return fused


def rerank(query: str, candidates: list[tuple[StoredChunk, float]]) -> list[tuple[StoredChunk, float]]:
    """Cheap, explainable reranker. Swap for a cross-encoder behind the same signature if evals justify it."""
    q_tokens = [t for t in tokenize(query) if len(t) > 2]
    paths = [p.lower() for p in _PATHLIKE.findall(query)]
    words = re.findall(r"[a-z0-9_]+", query.lower())
    trigrams = {" ".join(words[i : i + 3]) for i in range(len(words) - 2)}
    bigrams = {" ".join(words[i : i + 2]) for i in range(len(words) - 1)}
    out = []
    for chunk, score in candidates:
        text = (chunk.path + " " + (chunk.symbol or "") + " " + chunk.content).lower()
        overlap = sum(1 for t in set(q_tokens) if t in text) / (len(set(q_tokens)) or 1)
        bonus = 0.02 * overlap
        flat = " ".join(re.findall(r"[a-z0-9_]+", chunk.content.lower()))
        if any(g in flat for g in trigrams):
            bonus += 0.03  # an exact phrase from the query, e.g. an error message
        elif any(g in flat for g in bigrams):
            bonus += 0.01
        if any(p.endswith(chunk.path.lower()) or chunk.path.lower().endswith(p) for p in paths):
            bonus += 0.05  # query names this file explicitly (e.g. from a stack trace)
        if chunk.symbol and chunk.symbol.lower() in query.lower():
            bonus += 0.03
        out.append((chunk, score + bonus))
    return sorted(out, key=lambda x: -x[1])


class ContextEngine:
    def __init__(self, store: VectorStore, embedder: Embedder) -> None:
        self.store, self.embedder = store, embedder
        s = get_settings()
        self.query_cache: LRUCache[str, list[float]] = LRUCache(s.embedding_cache_size, s.embedding_cache_ttl_seconds)

    # ---------- ingestion ----------
    def index_files(
        self, db: Session, repo: Repository, files: dict[str, str], sha: str | None = None, full: bool = True
    ) -> dict:
        """Index {path: content}. full=True replaces the repo's index; False updates only given paths."""
        t0 = time.perf_counter()
        raw: list[RawChunk] = [c for path, src in sorted(files.items()) for c in chunk_file(path, src)]
        if full:
            self.store.delete_repo(repo.id)
            db.execute(delete(Chunk).where(Chunk.repo_id == repo.id))
            db.execute(delete(ImportSpec).where(ImportSpec.repo_id == repo.id))
        else:
            self.store.delete_paths(repo.id, list(files))
            db.execute(delete(Chunk).where(Chunk.repo_id == repo.id, Chunk.path.in_(list(files))))
            db.execute(delete(ImportSpec).where(ImportSpec.repo_id == repo.id, ImportSpec.path.in_(list(files))))
        for path, src in files.items():
            db.add_all(ImportSpec(repo_id=repo.id, path=path, spec=i) for i in sorted(extract_imports(path, src)))
        vectors = self.embedder.embed([c.content for c in raw]) if raw else []
        stored = []
        for c, vec in zip(raw, vectors, strict=True):
            cid = c.stable_id(repo.id)
            db.add(
                Chunk(
                    id=cid,
                    repo_id=repo.id,
                    team_id=repo.team_id,
                    path=c.path,
                    kind=c.kind,
                    symbol=c.symbol,
                    start_line=c.start_line,
                    end_line=c.end_line,
                    content=c.content,
                    content_hash=c.content_hash,
                )
            )
            stored.append(
                StoredChunk(
                    cid, repo.team_id, repo.id, c.path, c.kind, c.symbol, c.start_line, c.end_line, c.content, vec
                )
            )
        self.store.upsert(stored)
        repo.last_indexed_sha = sha or repo.last_indexed_sha
        repo.last_indexed_at = datetime.now(UTC)
        db.flush()
        repo.chunk_count = len(db.scalars(select(Chunk.id).where(Chunk.repo_id == repo.id)).all())
        db.commit()
        return {"files": len(files), "chunks": len(stored), "ms": round((time.perf_counter() - t0) * 1000, 1)}

    def warm_from_db(self, db: Session) -> int:
        """Memory store only: rebuild vectors from the relational chunk table after a restart."""
        if not isinstance(self.store, MemoryVectorStore):
            return 0
        rows = db.scalars(select(Chunk)).all()
        vecs = self.embedder.embed([r.content for r in rows]) if rows else []
        self.store.upsert(
            [
                StoredChunk(
                    r.id, r.team_id, r.repo_id, r.path, r.kind, r.symbol, r.start_line, r.end_line, r.content, v
                )
                for r, v in zip(rows, vecs, strict=True)
            ]
        )
        return len(rows)

    # ---------- structure ----------
    @staticmethod
    def import_graph(db: Session, repo_id: str) -> ImportGraph:
        files = set(db.scalars(select(Chunk.path).where(Chunk.repo_id == repo_id, Chunk.kind == "code").distinct()))
        imports: dict[str, set[str]] = {}
        for path, spec in db.execute(select(ImportSpec.path, ImportSpec.spec).where(ImportSpec.repo_id == repo_id)):
            imports.setdefault(path, set()).add(spec)
        return ImportGraph(files, imports)

    # ---------- retrieval ----------
    def _embed_query(self, query: str) -> list[float]:
        vec = self.query_cache.get(query)
        if vec is None:
            vec = self.embedder.embed([query])[0]
            self.query_cache.put(query, vec)
        return vec

    def search(
        self, team_id: str, query: str, repo_id: str | None = None, k: int = 5, kinds: list[str] | None = None
    ) -> list[SearchResult]:
        vec = self._embed_query(query)
        vector_hits = self.store.search_vector(team_id, repo_id, vec, 20)
        keyword_hits = self.store.search_keyword(team_id, repo_id, query, 20)
        fused = reciprocal_rank_fusion(vector_hits, keyword_hits)
        candidates = [v for v in fused.values() if not kinds or v[0].kind in kinds]
        ranked = rerank(query, sorted(candidates, key=lambda x: -x[1])[:30])[:k]
        return [SearchResult(c.id, c.path, c.symbol, c.kind, c.start_line, c.end_line, s, c.content) for c, s in ranked]


_engine: ContextEngine | None = None


def get_context_engine() -> ContextEngine:
    global _engine
    if _engine is None:
        s = get_settings()
        embedder = get_embedder()
        if s.vector_store == "pgvector":
            from app.db import get_engine

            store: VectorStore = PgVectorStore(get_engine(), embedder.dim)
        elif s.vector_store == "hnsw":
            store = HnswVectorStore(embedder.dim, s.hnsw_exact_below)
        else:
            store = MemoryVectorStore()
        _engine = ContextEngine(store, embedder)
    return _engine


def reset_context_engine() -> None:
    global _engine
    _engine = None
