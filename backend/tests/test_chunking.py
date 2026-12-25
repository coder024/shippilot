from app.context.chunking import MAX_LINES, chunk_file, chunk_js, chunk_log, chunk_markdown, chunk_python
from app.context.embeddings import HashingEmbedder, tokenize

PY = """import os

X = 1


def alpha(a):
    return a + 1


@decorator
class Beta:
    def m(self):
        return 2
"""


def test_python_chunks_per_symbol_with_decorators():
    chunks = chunk_python("pkg/mod.py", PY)
    symbols = [c.symbol for c in chunks]
    assert symbols == ["<module>", "alpha", "Beta"]
    beta = chunks[2]
    assert beta.content.splitlines()[1] == "@decorator"  # decorator stays with its class
    assert beta.start_line == 10
    assert all(c.content.startswith("# pkg/mod.py") for c in chunks)


def test_python_syntax_error_falls_back_to_plain():
    chunks = chunk_python("bad.py", "def broken(:\n  pass")
    assert len(chunks) == 1 and chunks[0].symbol is None


def test_long_function_is_split_with_overlap():
    body = "def big():\n" + "\n".join(f"    x{i} = {i}" for i in range(200))
    chunks = chunk_python("big.py", body)
    assert len(chunks) > 2
    assert all(len(c.content.splitlines()) <= MAX_LINES + 1 for c in chunks)
    assert chunks[1].start_line < chunks[0].end_line  # overlap


def test_js_chunks_by_declaration():
    src = "import x from 'y';\nexport function a() {\n  return 1;\n}\nexport const b = () => 2;\nclass C {}\n"
    names = [c.symbol for c in chunk_js("web/a.ts", src)]
    assert names == ["a", "b", "C"]


def test_markdown_by_heading():
    chunks = chunk_markdown("README.md", "# Title\nintro\n## Setup\nsteps\n## Usage\nrun it")
    assert [c.symbol for c in chunks] == ["Title", "Setup", "Usage"]


def test_log_windows_merge_around_errors():
    lines = [f"line {i}" for i in range(100)]
    lines[50] = "E   AssertionError: boom"
    lines[53] = "FAILED tests/test_x.py::t"
    chunks = chunk_log("ci.log", "\n".join(lines))
    assert len(chunks) == 1
    assert "AssertionError" in chunks[0].content and "FAILED" in chunks[0].content


def test_router_by_extension():
    assert chunk_file("a.py", "def f():\n  pass")[0].kind == "code"
    assert chunk_file("notes.md", "# a")[0].kind == "doc"
    assert chunk_file("x.log", "error here")[0].kind == "log"


def test_tokenize_splits_identifiers():
    toks = tokenize("getRefundAmount ledger_entry")
    assert {"get", "refund", "amount", "ledger", "entry", "getrefundamount", "ledger_entry"} <= set(toks)


def test_hashing_embedder_deterministic_and_normalized():
    e = HashingEmbedder(64)
    a, b = e.embed(["refund window"]), e.embed(["refund window"])
    assert a == b
    assert abs(sum(x * x for x in a[0]) - 1.0) < 1e-6
