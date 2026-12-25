"""Concurrency and crash behaviour: the cases that only show up in production."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.algorithms.ratelimit import TokenBucket
from app.api import deps
from app.context.embeddings import HashingEmbedder
from app.context.engine import ContextEngine
from app.context.store import HnswVectorStore, MemoryVectorStore, StoredChunk
from app.ingestion.jobs import JOBS, resume_run, run_agent
from app.ingestion.queue import MAX_ATTEMPTS, RedisQueue
from app.models import AgentRun, Approval, ApprovalStatus, RunStatus

REDIS_URL = os.environ.get("SHIPPILOT_TEST_REDIS_URL")


def _paused_run(client, headers) -> tuple[str, str]:
    body = {"agent": "ci_investigator", "input": {"run_id": "9000"}}
    run_id = client.post("/api/runs", json=body, headers=headers).json()["id"]
    approvals = client.get("/api/approvals", headers=headers).json()
    return run_id, next(a["id"] for a in approvals if a["run_id"] == run_id)


def test_simultaneous_decisions_have_exactly_one_winner(client, dev, admin):
    run_id, approval = _paused_run(client, dev)

    def decide(i: int) -> int:
        verb = "approve" if i % 2 else "reject"
        return client.post(f"/api/approvals/{approval}/{verb}", json={}, headers=admin).status_code

    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(decide, range(8)))
    assert sorted(codes) == [200] + [409] * 7
    steps = client.get(f"/api/runs/{run_id}", headers=dev).json()["steps"]
    assert sum(s["kind"] == "final" for s in steps) == 1


def test_duplicate_run_delivery_is_a_no_op(client, dev, db):
    run_id, _ = _paused_run(client, dev)
    assert run_agent({"run_id": run_id})["skipped"] == "duplicate delivery"
    assert db.query(Approval).filter_by(run_id=run_id).count() == 1


def test_crash_during_an_approved_write_fails_loudly_instead_of_repeating_it(db, seeded):
    run = AgentRun(team_id=seeded["team_id"], agent="ci_investigator", started_by="t", status=RunStatus.running)
    db.add(run)
    db.flush()
    approval = Approval(
        run_id=run.id, team_id=run.team_id, tool="tickets__create_issue", arguments={}, status=ApprovalStatus.approved
    )
    db.add(approval)
    db.commit()
    assert resume_run({"approval_id": approval.id})["status"] == "failed"
    db.refresh(run)
    assert "Check whether it was applied" in run.error


def test_rate_limit_returns_429_with_retry_after(client, dev, monkeypatch):
    monkeypatch.setitem(deps._BUCKETS, "search", TokenBucket(2, 0.1))
    codes = [client.get("/api/search", params={"q": "ledger"}, headers=dev) for _ in range(3)]
    assert [r.status_code for r in codes] == [200, 200, 429]
    assert int(codes[2].headers["Retry-After"]) >= 1


# ---------- blast radius ----------
def test_impact_api_and_team_isolation(client, dev, outsider, seeded):
    url = f"/api/repos/{seeded['repo_id']}/impact"
    r = client.get(url, params={"path": "src/payments/currency.py"}, headers=dev).json()
    affected = {a["path"]: a["distance"] for a in r["affected"]}
    assert affected["src/payments/refunds.py"] == 1 and affected["src/payments/api.py"] == 2
    assert set(r["tests"]) == {"tests/test_currency.py", "tests/test_refunds.py"}
    assert client.get(url, params={"path": "nope.py"}, headers=dev).status_code == 404
    assert client.get(url, params={"path": "src/payments/currency.py"}, headers=outsider).status_code == 404
    graph = client.get(f"/api/repos/{seeded['repo_id']}/graph", headers=dev).json()
    assert graph["cycles"] == [] and "web/src/Checkout.tsx" in graph["files"]


# ---------- stores ----------
def test_hnsw_store_agrees_with_exact_store_and_isolates_teams():
    emb = HashingEmbedder(64)
    texts = [f"function number {i} handles topic {i % 17} and case {i % 5}" for i in range(400)]
    chunks = [
        StoredChunk(f"c{i}", f"t{i % 2}", f"r{i % 4}", f"f{i}.py", "code", None, 1, 1, t, v)
        for i, (t, v) in enumerate(zip(texts, emb.embed(texts), strict=True))
    ]
    exact, hnsw = MemoryVectorStore(), HnswVectorStore(64)
    exact.upsert(chunks)
    hnsw.upsert(chunks)
    q = emb.embed(["topic 3 case 2"])[0]
    for repo in (None, "r2"):
        a, b = exact.search_vector("t0", repo, q, 10), hnsw.search_vector("t0", repo, q, 10)
        assert [round(h.score, 4) for h in a] == [round(h.score, 4) for h in b]
        assert all(h.chunk.team_id == "t0" and repo in (None, h.chunk.repo_id) for h in b)
    hnsw.delete_repo("r2")
    assert hnsw.search_vector("t0", "r2", q, 5) == [] and hnsw.count() == 300


def test_query_embeddings_are_cached():
    class Counting(HashingEmbedder):
        calls = 0

        def embed(self, texts):
            self.calls += 1
            return super().embed(texts)

    engine = ContextEngine(MemoryVectorStore(), emb := Counting(32))
    engine.search("t", "same question")
    engine.search("t", "same question")
    assert emb.calls == 1 and engine.query_cache.hits == 1


# ---------- queue (needs a real Redis) ----------
@pytest.fixture()
def queue(monkeypatch):
    if not REDIS_URL:
        pytest.skip("SHIPPILOT_TEST_REDIS_URL not set")
    q = RedisQueue(REDIS_URL, name="shippilot:test")
    q.r.delete(q.name, q.processing, q.dead, q.leases)
    yield q
    q.r.delete(q.name, q.processing, q.dead, q.leases)


@pytest.mark.integration
def test_job_from_a_dead_worker_is_recovered(queue, monkeypatch):
    seen = []
    monkeypatch.setitem(JOBS, "probe", lambda p: seen.append(p) or {})
    queue.enqueue("probe", {"n": 1})
    queue.r.blmove(queue.name, queue.processing, 1, "RIGHT", "LEFT")  # a worker takes it and dies
    assert queue.reap() == 0  # first sight: gets a lease, is not stolen
    raw = queue.r.lrange(queue.processing, 0, -1)[0]
    queue.r.zadd(queue.leases, {raw: time.time() - 1})
    assert queue.work_once(1) and seen == [{"n": 1}]
    assert queue.r.llen(queue.processing) == queue.r.zcard(queue.leases) == queue.r.llen(queue.name) == 0


@pytest.mark.integration
def test_failing_job_retries_then_goes_to_the_dead_letter_list(queue, monkeypatch):
    def boom(_):
        raise RuntimeError("boom")

    monkeypatch.setitem(JOBS, "probe", boom)
    queue.enqueue("probe", {})
    for _ in range(MAX_ATTEMPTS):
        assert queue.work_once(1)
    assert not queue.work_once(0.1)
    assert json.loads(queue.r.lrange(queue.dead, 0, -1)[0])["attempts"] == MAX_ATTEMPTS
    assert queue.r.llen(queue.processing) == 0
