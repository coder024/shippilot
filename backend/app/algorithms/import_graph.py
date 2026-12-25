"""Import graph of a repository: "if I change this file, what can break and which tests should run?"

Nodes are files, an edge a -> b means a imports b. Blast radius is a multi-source BFS over the reversed edges;
import cycles are strongly connected components (Tarjan). Both are O(V + E).

Limits: static imports only. Dynamic imports, HTTP calls and shared tables are invisible here.
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections import defaultdict, deque
from dataclasses import dataclass

_JS_IMPORT = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\(\s*)["'](\.{1,2}/[^"']+)["']""")
_JS_EXT = (".ts", ".tsx", ".js", ".jsx")


def extract_imports(path: str, source: str) -> set[str]:
    """Raw import specs, unresolved: which file a spec means depends on the other files in the repo."""
    if path.endswith(".py"):
        return _python_imports(path, source)
    if path.endswith(_JS_EXT):
        base = posixpath.dirname(path)
        return {f"js:{posixpath.normpath(posixpath.join(base, spec))}" for spec in _JS_IMPORT.findall(source)}
    return set()


def _python_imports(path: str, source: str) -> set[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    specs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            specs.update(f"py:{a.name}" for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            parts = node.module.split(".") if node.module else []
            if node.level:
                folder = posixpath.dirname(path).split("/")
                parts = folder[: len(folder) - (node.level - 1)] + parts
            specs.update("py:" + ".".join([*parts, a.name]) for a in node.names)
    return specs


def is_test(path: str) -> bool:
    name = posixpath.basename(path)
    return name.startswith("test_") or name.endswith("_test.py") or ".test." in name or ".spec." in name


@dataclass(frozen=True)
class Impacted:
    path: str
    distance: int
    via: str  # the file through which the change reaches this one


class ImportGraph:
    def __init__(self, files: set[str], imports: dict[str, set[str]]) -> None:
        self.files = files
        self._suffixes: dict[str, list[str]] = defaultdict(list)
        for f in sorted(files):
            if f.endswith(".py"):
                parts = f.removesuffix(".py").removesuffix("/__init__").split("/")
                for i in range(len(parts)):  # src/payments/db.py answers to payments.db and src.payments.db
                    self._suffixes[".".join(parts[i:])].append(f)
        self.edges: dict[str, set[str]] = {f: set() for f in files}
        self.reverse: dict[str, set[str]] = {f: set() for f in files}
        for src in sorted(files):
            for spec in imports.get(src, ()):
                dst = self._resolve(src, spec)
                if dst and dst != src:
                    self.edges[src].add(dst)
                    self.reverse[dst].add(src)

    def _resolve(self, src: str, spec: str) -> str | None:
        lang, _, target = spec.partition(":")
        if lang == "js":
            options = [target, *(target + e for e in _JS_EXT), *(f"{target}/index{e}" for e in _JS_EXT)]
            return next((o for o in options if o in self.files), None)
        # `from pkg import name`: name may be a submodule (pkg/name.py) or an attribute of pkg.
        for dotted in (target, target.rpartition(".")[0]):
            if matches := self._suffixes.get(dotted):
                return max(matches, key=lambda m: len(posixpath.commonprefix([m, src])))
        return None

    def impact(self, changed: list[str]) -> list[Impacted]:
        """Everything that transitively imports a changed file, nearest first."""
        seen = {c for c in changed if c in self.files}
        queue = deque((c, 0) for c in sorted(seen))
        out: list[Impacted] = []
        while queue:
            node, dist = queue.popleft()
            for parent in sorted(self.reverse[node]):
                if parent not in seen:
                    seen.add(parent)
                    out.append(Impacted(parent, dist + 1, node))
                    queue.append((parent, dist + 1))
        return out

    def tests_for(self, changed: list[str]) -> list[str]:
        direct = [c for c in changed if c in self.files and is_test(c)]
        return direct + [i.path for i in self.impact(changed) if is_test(i.path)]

    def cycles(self) -> list[list[str]]:
        """Tarjan's SCC, iterative so a long import chain can't overflow the Python stack."""
        index: dict[str, int] = {}
        low: dict[str, int] = {}
        stack: list[str] = []
        on_stack: set[str] = set()
        out: list[list[str]] = []
        for root in sorted(self.files):
            if root in index:
                continue
            index[root] = low[root] = len(index)
            stack.append(root)
            on_stack.add(root)
            work = [(root, iter(sorted(self.edges[root])))]
            while work:
                node, children = work[-1]
                child = next(children, None)
                if child is None:
                    work.pop()
                    if work:
                        low[work[-1][0]] = min(low[work[-1][0]], low[node])
                    if low[node] == index[node]:
                        scc: list[str] = []
                        while not scc or scc[-1] != node:
                            scc.append(stack.pop())
                            on_stack.discard(scc[-1])
                        if len(scc) > 1:
                            out.append(sorted(scc))
                elif child not in index:
                    index[child] = low[child] = len(index)
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(self.edges[child]))))
                elif child in on_stack:
                    low[node] = min(low[node], index[child])
        return out
