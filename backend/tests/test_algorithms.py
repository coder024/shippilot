import random

import numpy as np
import pytest

from app.algorithms.hnsw import HNSWIndex
from app.algorithms.import_graph import ImportGraph, extract_imports
from app.algorithms.lru import LRUCache
from app.algorithms.ratelimit import TokenBucket


def _clustered(n: int, dim: int, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    centres = rng.normal(size=(20, dim))
    v = centres[rng.integers(0, 20, n)] + 0.6 * rng.normal(size=(n, dim))
    return v / np.linalg.norm(v, axis=1, keepdims=True)


# ---------- HNSW ----------
def test_hnsw_recall_against_exact_search_with_fewer_comparisons():
    data, queries = _clustered(1500, 32), _clustered(40, 32, seed=1)
    index = HNSWIndex(32)
    for i, v in enumerate(data):
        index.add(str(i), v)
    index.distance_computations = 0
    hits = 0
    for q in queries:
        exact = set(np.argsort(-(data @ q))[:10].astype(str))
        hits += len(exact & {k for k, _ in index.search(q, 10)})
    assert hits / 400 >= 0.95
    assert index.distance_computations / 40 < 750  # under half of the 1500 an exact scan needs


def test_hnsw_delete_replace_and_rebuild():
    data = _clustered(300, 16)
    index = HNSWIndex(16)
    for i, v in enumerate(data):
        index.add(str(i), v)
    for i in range(200):
        assert index.remove(str(i))
    assert not index.remove("0") and len(index) == 100
    assert all(int(k) >= 200 for k, _ in index.search(data[0], 50))
    index.add("250", -data[250])  # replace: the old vector must be gone
    top = index.search(data[250], 1)[0]
    assert top[0] != "250"
    assert index.search(-data[250], 1)[0][0] == "250"


def test_hnsw_selective_filter_still_fills_k():
    data = _clustered(600, 16)
    index = HNSWIndex(16)
    for i, v in enumerate(data):
        index.add(str(i), v)
    got = index.search(data[1], 5, accept=lambda k: int(k) % 60 == 0)
    assert len(got) == 5 and all(int(k) % 60 == 0 for k, _ in got)


def test_hnsw_edges():
    index = HNSWIndex(4)
    assert index.search([1, 0, 0, 0], 3) == []
    index.add("a", [1, 0, 0, 0])
    index.remove("a")
    assert index.search([1, 0, 0, 0], 3) == []
    index.add("b", [0, 0, 0, 0])  # zero vector must not divide by zero
    assert index.search([1, 0, 0, 0], 3)[0][0] == "b"
    with pytest.raises(ValueError):
        index.add("c", [1, 2])


# ---------- LRU ----------
def test_lru_matches_a_simple_model():
    rng, cache, model = random.Random(3), LRUCache[int, int](5, 1e9), {}
    for step in range(3000):
        key = rng.randrange(12)
        if rng.random() < 0.5:
            model.pop(key, None)
            model[key] = step  # dicts keep insertion order, so the first key is the least recent
            if len(model) > 5:
                del model[next(iter(model))]
            cache.put(key, step)
        else:
            expected = model.get(key)
            if key in model:
                model[key] = model.pop(key)
            assert cache.get(key) == expected
        assert len(cache) == len(model)


def test_lru_ttl():
    now = [0.0]
    c = LRUCache[str, int](2, 10, clock=lambda: now[0])
    c.put("a", 1)
    now[0] = 9.9
    assert c.get("a") == 1
    now[0] = 10
    assert c.get("a") is None and len(c) == 0


# ---------- token bucket ----------
def test_token_bucket_burst_refill_and_isolation():
    now = [0.0]
    b = TokenBucket(3, 0.5, clock=lambda: now[0])
    assert [b.take("u") for _ in range(3)] == [0, 0, 0]
    assert b.take("u") == pytest.approx(2.0)
    assert b.take("other") == 0
    now[0] = 2.0
    assert b.take("u") == 0 and b.take("u") > 0


def test_token_bucket_memory_is_bounded_without_forgiving_active_callers():
    now = [0.0]
    b = TokenBucket(1, 1, clock=lambda: now[0], max_keys=100)
    for i in range(100):
        b.take(f"old{i}")
    now[0] = 5
    b.take("new")
    assert len(b._state) == 1 and b.take("new") > 0


# ---------- import graph ----------
def _graph(files: dict[str, str]) -> ImportGraph:
    return ImportGraph(set(files), {p: extract_imports(p, s) for p, s in files.items()})


def test_import_resolution_python_and_typescript():
    g = _graph(
        {
            "src/pay/__init__.py": "",
            "src/pay/a.py": "from . import b\nfrom .sub.c import f\nimport os",
            "src/pay/b.py": "def g():\n    from pay.sub import c",
            "src/pay/sub/__init__.py": "",
            "src/pay/sub/c.py": "from ..b import g",
            "web/x.tsx": "import { y } from './y';\nimport React from 'react';",
            "web/y/index.ts": "export const y = 1;",
        }
    )
    assert g.edges["src/pay/a.py"] == {"src/pay/b.py", "src/pay/sub/c.py"}
    assert g.edges["src/pay/b.py"] == {"src/pay/sub/c.py"}
    assert g.edges["web/x.tsx"] == {"web/y/index.ts"}
    assert g.cycles() == [["src/pay/b.py", "src/pay/sub/c.py"]]


def test_impact_is_nearest_first_and_survives_cycles():
    g = _graph(
        {
            "a.py": "import c",
            "b.py": "import a",
            "c.py": "import b",
            "tests/test_b.py": "import b",
            "tests/test_z.py": "import json",
        }
    )
    impacted = g.impact(["a.py"])
    assert [(i.path, i.distance, i.via) for i in impacted] == [
        ("b.py", 1, "a.py"),
        ("c.py", 2, "b.py"),
        ("tests/test_b.py", 2, "b.py"),
    ]
    assert g.tests_for(["a.py"]) == ["tests/test_b.py"]
    assert g.impact(["missing.py"]) == []


def test_cycles_handles_very_long_chains():
    n = 5000
    files = {f"m{i}.py" for i in range(n)}
    g = ImportGraph(files, {f"m{i}.py": {f"py:m{(i + 1) % n}"} for i in range(n)})
    assert len(g.cycles()[0]) == n
