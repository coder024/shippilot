"""Recall and cost of our HNSW index against an exact scan.   python -m evals.bench_hnsw

"Comparisons" (vector distances computed per query) is the number to look at: it is what the algorithm controls and
doesn't depend on language or hardware. Wall time also reflects pure Python against numpy's compiled scan.
"""

import json
import time
from pathlib import Path

import numpy as np

from app.algorithms.hnsw import HNSWIndex

DIM, QUERIES, K = 128, 100, 10


def clustered(n: int, seed: int) -> np.ndarray:
    centres = np.random.default_rng(0).normal(size=(50, DIM))
    rng = np.random.default_rng(seed)
    v = centres[rng.integers(0, 50, n)] + 0.7 * rng.normal(size=(n, DIM))
    return (v / np.linalg.norm(v, axis=1, keepdims=True)).astype(np.float32)


def main() -> None:
    queries, rows = clustered(QUERIES, 99), []
    data = clustered(20_000, 1)
    index, build_s, done = HNSWIndex(DIM), 0.0, 0
    for n in (1_000, 5_000, 20_000):
        t0 = time.perf_counter()
        for i in range(done, n):
            index.add(str(i), data[i])
        build_s, done = build_s + time.perf_counter() - t0, n
        t0 = time.perf_counter()
        truth = [set(np.argpartition(-(data[:n] @ q), K)[:K].astype(str)) for q in queries]
        exact_ms = (time.perf_counter() - t0) * 1000 / QUERIES
        for ef in (32, 64, 128):
            index.distance_computations = 0
            t0 = time.perf_counter()
            got = [{key for key, _ in index.search(q, K, ef=ef)} for q in queries]
            ms = (time.perf_counter() - t0) * 1000 / QUERIES
            recall = sum(len(a & b) for a, b in zip(truth, got, strict=True)) / (QUERIES * K)
            rows.append(
                {
                    "vectors": n,
                    "ef": ef,
                    "recall_at_10": round(recall, 3),
                    "comparisons": round(index.distance_computations / QUERIES),
                    "hnsw_ms": round(ms, 2),
                    "exact_numpy_ms": round(exact_ms, 2),
                    "build_s": round(build_s, 1),
                }
            )
            print(rows[-1], flush=True)
    out = Path(__file__).parent / "reports" / "hnsw_benchmark.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
