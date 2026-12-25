# Data structures and algorithms

Each one is here because the product needs it. Code: `backend/app/algorithms`. Tests: `backend/tests/test_algorithms.py`.

| Structure | Used for | Time | Space |
|---|---|---|---|
| HNSW graph + two heaps | Vector search | search ~O(log n + ef·M) expected | O(n·(d+M)) |
| Reverse BFS | "What does this change break?" | O(V+E) | O(V) |
| Tarjan's SCC, iterative | Import cycles | O(V+E) | O(V) |
| Suffix hash map | Resolving `payments.db` to a file | O(1) average | O(files·depth) |
| Hash map + doubly linked list (LRU + TTL) | Caching query embeddings | O(1) | O(capacity) |
| Token bucket | Rate limiting | O(1) | O(active users) |
| Sorted set | Job leases | O(log n) | O(jobs in flight) |
| Rank fusion (RRF) | Merging vector and keyword results | O(k log k) | O(k) |

## HNSW benchmark

`python -m evals.bench_hnsw`: 128 dimensions, synthetic clustered vectors, 100 queries, recall@10 against an exact scan, ef = 64, on a 2-core machine.

| Vectors | Recall@10 | Comparisons per query | Exact scan compares | HNSW (Python) | Exact (numpy) |
|---|---|---|---|---|---|
| 1,000 | 100% | 611 | 1,000 | 0.40 ms | 0.02 ms |
| 5,000 | 100% | 438 | 5,000 | 0.36 ms | 0.10 ms |
| 20,000 | 100% | 519 | 20,000 | 0.45 ms | 0.43 ms |

**How to read it:** 20x more data, and the work per query stays about flat. But for small data the *exact scan is faster*, because numpy is compiled and this index is Python. They break even at about 20,000 vectors, so `HnswVectorStore` uses an exact scan below that (`hnsw_exact_below`). Building 20,000 vectors takes about 30 s.

**Would I use this in production?** No. pgvector has a C implementation, and it is what the Docker and AWS configurations use. I wrote this one to understand the parameters I'm tuning: `M` (links per node), `ef` (beam width: recall against speed).

Try it in the app: `SHIPPILOT_VECTOR_STORE=hnsw SHIPPILOT_HNSW_EXACT_BELOW=0`. The retrieval eval gives the same scores as exact search.

## Be ready to explain

1. **Why two heaps in HNSW search?** The min-heap gives the closest unexplored node; the max-heap drops the worst result kept. Stop when the closest unexplored node is further than the worst result.
2. **Why tombstones for deletes?** Removing a node can disconnect the graph. A dead node still routes but is never returned; the index is rebuilt when a third are dead.
3. **Why BFS and not DFS for impact?** BFS finds the shortest path first, so files come out nearest first.
4. **Why is Tarjan iterative?** Python's recursion limit is 1,000. The test uses a cycle of 5,000 files.
5. **Why a linked list in the LRU?** Moving an entry to the front must be O(1), which an array can't do.
6. **Token bucket or sliding window?** A bucket allows short bursts and needs two numbers per user. A sliding log is exact but stores every request.

This does not replace interview practice. Coding rounds still ask unseen problems under time pressure.
