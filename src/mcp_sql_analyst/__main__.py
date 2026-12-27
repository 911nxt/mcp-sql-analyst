"""CLI entry point for `python -m mcp_sql_analyst`."""

from __future__ import annotations

import argparse

from mcp_sql_analyst.config import get_settings
from mcp_sql_analyst.server import create_server


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="mcp-sql-analyst",
        description="Read-only MCP server with AST-based SQL guardrails.",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "sse", "streamable-http"),
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    args = parser.parse_args()

    settings = get_settings()
    server = create_server(settings=settings)
    server.run(transport=args.transport)


if __name__ == "__main__":
    main()
