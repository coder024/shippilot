"""Tool registry: connects to MCP servers with an MCP client and exposes their tools to agents.

Tool names are namespaced `<server>__<tool>` (e.g. `ci__get_job_logs`) so two servers can both have a
`search` tool. Whether a tool needs approval comes from the server's MCP `readOnlyHint` annotation.
"""

from __future__ import annotations

import json
from contextlib import AsyncExitStack
from typing import Any

from mcp import Client
from mcp.server.mcpserver import MCPServer

from app.agents.llm import ToolSpec

SEP = "__"


class ToolRegistry:
    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self._clients: dict[str, Client] = {}
        self.specs: dict[str, ToolSpec] = {}

    @classmethod
    async def connect(cls, servers: dict[str, MCPServer | Any]) -> ToolRegistry:
        """servers: {namespace: MCPServer instance | StdioServerParameters | URL}. All go through MCP."""
        self = cls()
        for ns, target in servers.items():
            client = await self._stack.enter_async_context(Client(target))
            self._clients[ns] = client
            for t in (await client.list_tools()).tools:
                ann = t.annotations
                read_only = True if ann is None or ann.read_only_hint is None else bool(ann.read_only_hint)
                self.specs[f"{ns}{SEP}{t.name}"] = ToolSpec(
                    f"{ns}{SEP}{t.name}", t.description or "", t.input_schema, read_only
                )
        return self

    async def close(self) -> None:
        await self._stack.aclose()

    async def __aenter__(self) -> ToolRegistry:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def call(self, name: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        ns, _, tool = name.partition(SEP)
        if ns not in self._clients or name not in self.specs:
            return False, {"error": f"unknown tool {name}"}
        result = await self._clients[ns].call_tool(tool, arguments)
        return (not result.is_error), _decode(result)


def _decode(result: Any) -> Any:
    """Prefer MCP structured content (lists/None come wrapped as {"result": ...}); else parse text blocks."""
    sc = result.structured_content
    if sc is not None:
        return sc["result"] if isinstance(sc, dict) and set(sc) == {"result"} else sc
    texts = [getattr(c, "text", "") for c in result.content]
    parsed: list[Any] = []
    for t in texts:
        try:
            parsed.append(json.loads(t))
        except json.JSONDecodeError:
            parsed.append(t)
    if not parsed:
        return None
    return parsed[0] if len(parsed) == 1 else parsed
