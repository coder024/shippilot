"""Real-provider code paths, exercised against mocked HTTP (no network, no keys)."""

import json

import httpx
import pytest

from app.agents import llm as llm_mod
from app.agents.llm import AnthropicLLM, OpenAILLM, ToolSpec, cost_usd
from app.mcp_servers.backends import GitHubBackend

CONVO = [
    {"role": "user", "content": "investigate run 1"},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "a", "name": "ci__get_run", "arguments": {"run_id": "1"}},
            {"id": "b", "name": "github__get_commit", "arguments": {"sha": "x"}},
        ],
    },
    {"role": "tool", "tool_call_id": "a", "name": "ci__get_run", "content": "{}"},
    {"role": "tool", "tool_call_id": "b", "name": "github__get_commit", "content": "{}"},
]
TOOLS = [ToolSpec("ci__get_run", "d", {"type": "object", "properties": {"run_id": {"type": "string"}}})]


def _patch_async_client(monkeypatch, handler):
    real = httpx.AsyncClient

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", factory)


def test_anthropic_wire_groups_parallel_tool_results():
    wire = AnthropicLLM._to_wire(CONVO)
    assert [m["role"] for m in wire] == ["user", "assistant", "user"]
    assert [b["type"] for b in wire[1]["content"]] == ["tool_use", "tool_use"]
    assert [b["tool_use_id"] for b in wire[2]["content"]] == ["a", "b"]


def test_openai_wire_format():
    wire = OpenAILLM._to_wire("sys", CONVO)
    assert wire[0] == {"role": "system", "content": "sys"}
    assert json.loads(wire[2]["tool_calls"][0]["function"]["arguments"]) == {"run_id": "1"}
    assert [m["role"] for m in wire[3:]] == ["tool", "tool"]


async def test_anthropic_complete_parses_tool_use(monkeypatch):
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(req.content)
        seen["key"] = req.headers["x-api-key"]
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "text", "text": "Reading logs."},
                    {"type": "tool_use", "id": "t1", "name": "ci__get_run", "input": {"run_id": "1"}},
                ],
                "usage": {"input_tokens": 1200, "output_tokens": 80},
            },
        )

    _patch_async_client(monkeypatch, handler)
    resp = await AnthropicLLM("k-123", "claude-sonnet-5-5").complete("sys", CONVO[:1], TOOLS, {})
    assert seen["key"] == "k-123" and seen["body"]["tools"][0]["name"] == "ci__get_run"
    assert resp.tool_calls[0].arguments == {"run_id": "1"} and resp.input_tokens == 1200
    assert cost_usd("claude-sonnet-5-5", 1200, 80) == pytest.approx(0.0048)


async def test_openai_complete_parses_tool_calls(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "type": "function",
                                    "function": {"name": "ci__get_run", "arguments": '{"run_id":"2"}'},
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    _patch_async_client(monkeypatch, handler)
    resp = await OpenAILLM("k", "gpt-4.1-mini").complete("sys", CONVO[:1], TOOLS, {})
    assert resp.tool_calls[0].name == "ci__get_run" and resp.tool_calls[0].arguments == {"run_id": "2"}


def _github(handler) -> GitHubBackend:
    gh = GitHubBackend("tok", "acme/pay")
    gh.client = httpx.Client(base_url=GitHubBackend.API, transport=httpx.MockTransport(handler))
    return gh


def test_github_backend_maps_commits_runs_and_issues():
    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p == "/repos/acme/pay/commits/abc":
            return httpx.Response(
                200,
                json={
                    "sha": "abc",
                    "commit": {"message": "m", "author": {"name": "dev", "date": "d"}},
                    "files": [{"filename": "a.py", "status": "modified", "patch": "+x"}],
                },
            )
        if p == "/repos/acme/pay/actions/runs":
            assert req.url.params["status"] == "failure"
            return httpx.Response(
                200,
                json={
                    "workflow_runs": [
                        {
                            "id": 7,
                            "name": "CI",
                            "head_branch": "main",
                            "head_sha": "abc",
                            "conclusion": "failure",
                            "created_at": "t",
                        }
                    ]
                },
            )
        if p == "/search/issues":
            assert "repo:acme/pay" in req.url.params["q"] and 'label:"sev1"' in req.url.params["q"]
            return httpx.Response(
                200, json={"items": [{"number": 3, "title": "t", "labels": [{"name": "sev1"}], "state": "open"}]}
            )
        if p == "/repos/acme/pay/issues" and req.method == "POST":
            return httpx.Response(201, json={"number": 9, "html_url": "https://github.com/acme/pay/issues/9"})
        return httpx.Response(404, json={})

    gh = _github(handler)
    assert gh.get_commit("abc")["files"] == [{"path": "a.py", "status": "modified", "patch": "+x"}]
    assert gh.list_runs("failure", 5)[0]["run_id"] == "7"
    assert gh.search_issues("", ["sev1"], "open")[0]["labels"] == ["sev1"]
    assert gh.create_issue("t", "b", [])["id"] == "9"
    assert gh.get_file("missing.py") is None
