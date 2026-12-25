from app.context.embeddings import HashingEmbedder
from app.context.engine import ContextEngine, get_context_engine, reciprocal_rank_fusion
from app.context.store import Hit, MemoryVectorStore, StoredChunk
from app.models import Repository, Team


def _chunk(cid: str, path: str = "a.py") -> StoredChunk:
    return StoredChunk(cid, "t", "r", path, "code", None, 1, 1, "x", [1.0])


def test_rrf_rewards_items_in_both_lists():
    a, b, c = _chunk("a"), _chunk("b"), _chunk("c")
    fused = reciprocal_rank_fusion([Hit(a, 0.9), Hit(b, 0.8)], [Hit(b, 5.0), Hit(c, 4.0)])
    ranked = sorted(fused, key=lambda k: -fused[k][1])
    assert ranked[0] == "b"


def test_search_finds_the_right_file(seeded):
    hits = get_context_engine().search(seeded["team_id"], "outside refund window", repo_id=seeded["repo_id"])
    assert "src/payments/refunds.py" in [h.path for h in hits[:3]]


def test_search_by_exact_identifier(seeded):
    hits = get_context_engine().search(seeded["team_id"], "HIGH_RISK_THRESHOLD")
    assert hits[0].path == "src/payments/fraud.py"


def test_team_isolation(seeded):
    assert get_context_engine().search("some-other-team", "refund window") == []


def test_ci_logs_are_indexed(seeded):
    hits = get_context_engine().search(seeded["team_id"], "No matching distribution found for pydantic", kinds=["log"])
    assert hits and hits[0].path.startswith("ci-logs/")


def test_incremental_reindex_replaces_only_given_paths(db):
    team = Team(name="Inc")
    db.add(team)
    db.flush()
    repo = Repository(team_id=team.id, name="inc", source="x")
    db.add(repo)
    db.commit()
    engine = ContextEngine(MemoryVectorStore(), HashingEmbedder(64))
    engine.index_files(db, repo, {"a.py": "def apple():\n  pass", "b.py": "def banana():\n  pass"})
    engine.index_files(db, repo, {"a.py": "def avocado():\n  pass"}, full=False)
    symbols = {h.symbol for h in engine.search(team.id, "avocado banana apple", k=10)}
    assert "avocado" in symbols and "banana" in symbols and "apple" not in symbols
    assert repo.chunk_count == 2
