"""Run one ShipPilot MCP server over stdio so external MCP clients can use it.

    python -m app.mcp_servers.stdio github
    python -m app.mcp_servers.stdio context --team <team_id>

Example Claude Desktop config:
    {"mcpServers": {"shippilot-ci": {"command": "python", "args": ["-m", "app.mcp_servers.stdio", "ci"],
                                     "cwd": "/path/to/shippilot/backend"}}}
"""

from __future__ import annotations

import argparse

from app.mcp_servers.backends import get_backend
from app.mcp_servers.servers import (
    build_ci_server,
    build_context_server,
    build_github_server,
    build_tickets_server,
)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("server", choices=["github", "ci", "tickets", "context"])
    p.add_argument("--team", default=None)
    p.add_argument("--repo", default=None)
    a = p.parse_args()
    if a.server == "context":
        from app.context.engine import get_context_engine
        from app.db import create_all, session_factory

        create_all()
        with session_factory()() as db:
            get_context_engine().warm_from_db(db)
        server = build_context_server(a.team or "", a.repo)
    else:
        builder = {"github": build_github_server, "ci": build_ci_server, "tickets": build_tickets_server}
        server = builder[a.server](get_backend())
    server.run("stdio")


if __name__ == "__main__":
    main()
