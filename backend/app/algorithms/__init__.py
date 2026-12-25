"""Data structures and algorithms the platform runs on, implemented from first principles.

hnsw          approximate nearest neighbours (layered graph + heaps)  -> vector search
import_graph  reverse BFS, Tarjan SCC                                  -> blast radius / test selection
lru           hash map + doubly linked list, with TTL                  -> query-embedding cache
ratelimit     token bucket                                             -> API protection
"""
