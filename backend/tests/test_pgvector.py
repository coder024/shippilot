"""Runs only against a real Postgres with pgvector (CI service container):
SHIPPILOT_TEST_PG_URL=postgresql+psycopg://shippilot:shippilot@localhost:5432/shippilot pytest -m integration
"""

import os

import pytest

from app.context.embeddings import HashingEmbedder
from app.context.store import PgVectorStore, StoredChunk

PG_URL = os.environ.get("SHIPPILOT_TEST_PG_URL")
pytestmark = [pytest.mark.integration, pytest.mark.skipif(not PG_URL, reason="SHIPPILOT_TEST_PG_URL not set")]


@pytest.fixture()
def store():
    from sqlalchemy import create_engine, text

    engine = create_engine(PG_URL)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS chunk_embeddings"))
    return PgVectorStore(engine, 64)


def _chunks(emb: HashingEmbedder, team: str, docs: dict[str, str]) -> list[StoredChunk]:
    vecs = emb.embed(list(docs.values()))
    return [
        StoredChunk(f"{team}:{p}", team, "repo", p, "code", None, 1, 1, c, v)
        for (p, c), v in zip(docs.items(), vecs, strict=True)
    ]


def test_hybrid_legs_and_team_isolation(store):
    emb = HashingEmbedder(64)
    store.upsert(_chunks(emb, "t1", {"refunds.py": "refund window days expired", "ledger.py": "double entry ledger"}))
    store.upsert(_chunks(emb, "t2", {"secret.py": "refund window secret"}))
    vec_hits = store.search_vector("t1", None, emb.embed(["refund window"])[0], 5)
    kw_hits = store.search_keyword("t1", None, "ledger entry", 5)
    assert vec_hits[0].chunk.path == "refunds.py"
    assert kw_hits[0].chunk.path == "ledger.py"
    assert all(h.chunk.team_id == "t1" for h in vec_hits + kw_hits)
    store.delete_repo("repo")
    assert store.count() == 0
