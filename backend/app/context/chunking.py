"""Code-aware chunking.

Fixed-size chunks cut functions in half, so retrieval returns fragments an agent can't reason about.
Instead we split by structure:
  * Python  -> one chunk per top-level function / class (via the `ast` module), plus module header
  * JS / TS -> one chunk per function, class, or exported const (regex on declaration lines)
  * Markdown -> one chunk per heading section
  * CI logs  -> windows around error lines, so the failing assertion and its traceback stay together
Anything too large is split again on line boundaries with overlap.
"""

from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass

MAX_LINES = 80
OVERLAP = 10


@dataclass(frozen=True)
class RawChunk:
    path: str
    kind: str
    content: str
    start_line: int
    end_line: int
    symbol: str | None = None

    def stable_id(self, repo_id: str) -> str:
        key = f"{repo_id}:{self.path}:{self.symbol}:{self.start_line}"
        return hashlib.sha256(key.encode()).hexdigest()[:40]

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.content.encode()).hexdigest()


def _split_long(chunk: RawChunk) -> list[RawChunk]:
    lines = chunk.content.splitlines()
    if len(lines) <= MAX_LINES:
        return [chunk]
    out: list[RawChunk] = []
    step = MAX_LINES - OVERLAP
    for i in range(0, len(lines), step):
        part = lines[i : i + MAX_LINES]
        if not part:
            break
        out.append(
            RawChunk(
                chunk.path,
                chunk.kind,
                "\n".join(part),
                chunk.start_line + i,
                chunk.start_line + i + len(part) - 1,
                f"{chunk.symbol}#{len(out) + 1}" if chunk.symbol else None,
            )
        )
        if i + MAX_LINES >= len(lines):
            break
    return out


def chunk_python(path: str, source: str) -> list[RawChunk]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return chunk_plain(path, source, kind="code")
    lines = source.splitlines()
    chunks: list[RawChunk] = []
    covered: set[int] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            start = min([d.lineno for d in node.decorator_list] + [node.lineno])
            end = node.end_lineno or node.lineno
            body = "\n".join(lines[start - 1 : end])
            # Prefix with the file path so retrieval can match on module names too.
            content = f"# {path}\n{body}"
            chunks.append(RawChunk(path, "code", content, start, end, node.name))
            covered.update(range(start, end + 1))
    header = [ln for i, ln in enumerate(lines, 1) if i not in covered and ln.strip()]
    if header:
        chunks.insert(0, RawChunk(path, "code", f"# {path}\n" + "\n".join(header), 1, max(1, len(lines)), "<module>"))
    return [c for ch in chunks for c in _split_long(ch)]


_JS_DECL = re.compile(r"^(export\s+)?(default\s+)?(async\s+)?(function\s+(\w+)|class\s+(\w+)|const\s+(\w+)\s*=)", re.M)


def chunk_js(path: str, source: str) -> list[RawChunk]:
    lines = source.splitlines()
    starts = [(m.start(), next(g for g in m.groups()[4:] if g)) for m in _JS_DECL.finditer(source)]
    if not starts:
        return chunk_plain(path, source, kind="code")
    chunks = []
    offsets = [source.count("\n", 0, pos) + 1 for pos, _ in starts] + [len(lines) + 1]
    for (_, name), start, nxt in zip(starts, offsets, offsets[1:], strict=False):
        body = "\n".join(lines[start - 1 : nxt - 1]).rstrip()
        chunks.append(RawChunk(path, "code", f"// {path}\n{body}", start, nxt - 1, name))
    return [c for ch in chunks for c in _split_long(ch)]


def chunk_markdown(path: str, source: str) -> list[RawChunk]:
    lines = source.splitlines()
    heads = [i for i, ln in enumerate(lines) if ln.startswith("#")] or [0]
    if heads[0] != 0:
        heads.insert(0, 0)
    chunks = []
    for a, b in zip(heads, heads[1:] + [len(lines)], strict=False):
        text = "\n".join(lines[a:b]).strip()
        if text:
            title = lines[a].lstrip("# ").strip() if lines[a].startswith("#") else None
            chunks.append(RawChunk(path, "doc", text, a + 1, b, title))
    return [c for ch in chunks for c in _split_long(ch)]


_ERROR_LINE = re.compile(r"(error|failed|exception|traceback|assert|fatal|timed? ?out)", re.I)


def chunk_log(path: str, source: str, window: int = 12) -> list[RawChunk]:
    lines = source.splitlines()
    hits = [i for i, ln in enumerate(lines) if _ERROR_LINE.search(ln)]
    if not hits:
        return chunk_plain(path, source, kind="log")
    # Merge overlapping windows so one traceback becomes one chunk.
    spans: list[list[int]] = []
    for h in hits:
        a, b = max(0, h - window), min(len(lines), h + window)
        if spans and a <= spans[-1][1]:
            spans[-1][1] = b
        else:
            spans.append([a, b])
    return [RawChunk(path, "log", "\n".join(lines[a:b]), a + 1, b, f"errors@{a + 1}") for a, b in spans]


def chunk_plain(path: str, source: str, kind: str = "doc") -> list[RawChunk]:
    lines = source.splitlines() or [""]
    return _split_long(RawChunk(path, kind, source, 1, len(lines), None))


def chunk_file(path: str, source: str) -> list[RawChunk]:
    lower = path.lower()
    if lower.endswith(".py"):
        return chunk_python(path, source)
    if lower.endswith((".ts", ".tsx", ".js", ".jsx")):
        return chunk_js(path, source)
    if lower.endswith((".md", ".rst")):
        return chunk_markdown(path, source)
    if lower.endswith(".log"):
        return chunk_log(path, source)
    return chunk_plain(path, source)
