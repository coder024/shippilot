from mcp import Client

from app.agents.tools import ToolRegistry
from app.config import get_settings
from app.mcp_servers.backends import FixtureBackend
from app.mcp_servers.servers import build_all, build_github_server


def _backend() -> FixtureBackend:
    return FixtureBackend(get_settings().demo_data_dir)


async def test_servers_speak_mcp_and_mark_write_tools(seeded):
    registry = await ToolRegistry.connect(build_all(_backend(), seeded["team_id"], seeded["repo_id"]))
    async with registry:
        specs = registry.specs
        assert {"github__get_commit", "ci__get_job_logs", "tickets__create_issue", "context__search"} <= set(specs)
        writes = {n for n, s in specs.items() if not s.read_only}
        assert writes == {"github__open_draft_pr", "tickets__create_issue", "tickets__add_comment"}


async def test_list_results_round_trip_as_lists(seeded):
    async with await ToolRegistry.connect(build_all(_backend(), seeded["team_id"], None)) as reg:
        ok, runs = await reg.call("ci__list_runs", {"status": "failure", "limit": 3})
        assert ok and isinstance(runs, list) and len(runs) == 3
        ok, hits = await reg.call("context__search", {"query": "ledger balance", "k": 1})
        assert ok and isinstance(hits, list) and len(hits) == 1
        ok, missing = await reg.call("nope__tool", {})
        assert not ok


async def test_get_file_blocks_path_traversal():
    async with Client(build_github_server(_backend())) as c:
        r = await c.call_tool("get_file", {"path": "../../../../etc/passwd"})
        assert "not found" in r.content[0].text
        r = await c.call_tool("get_file", {"path": "src/payments/refunds.py"})
        assert "REFUND_WINDOW_DAYS" in r.content[0].text


def test_fixture_writes_are_recorded():
    b = _backend()
    b.create_issue("t", "b", ["x"])
    b.open_draft_pr("t", "b", "br", {"a.ts": "x"})
    assert [w["type"] for w in b.writes] == ["issue", "pull_request"]
