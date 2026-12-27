"""FastMCP server exposing read-only SQL analytics tools, resources, and prompts."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from mcp_sql_analyst.config import Settings, get_settings
from mcp_sql_analyst.db import DatabaseAdapter, create_adapter


def _format_table_markdown(schema: dict[str, Any]) -> str:
    """Render a table schema dictionary as clean Markdown."""
    lines = [
        f"## `{schema['table_name']}` ({schema['row_count']} rows)",
        "",
        "| Column | Type | Nullable | Primary Key | Default |",
        "| --- | --- | --- | --- | --- |",
    ]
    for col in schema["columns"]:
        nullable = "Yes" if col["nullable"] else "No"
        pk = "Yes" if col["primary_key"] else "No"
        default = f"`{col['default_value']}`" if col["default_value"] is not None else "—"
        lines.append(f"| `{col['name']}` | `{col['type']}` | {nullable} | {pk} | {default} |")

    if schema["foreign_keys"]:
        lines.append("")
        lines.append("**Foreign Keys**")
        for fk in schema["foreign_keys"]:
            lines.append(
                f"- `{fk['column']}` -> "
                f"`{fk['references_table']}.{fk['references_column']}`"
            )
    return "\n".join(lines)


def create_server(
    settings: Settings | None = None,
    adapter: DatabaseAdapter | None = None,
) -> FastMCP:
    """Build and configure the `mcp-sql-analyst` FastMCP server instance."""
    resolved_settings = settings or get_settings()
    db = adapter or create_adapter(resolved_settings)

    server = FastMCP(
        "mcp-sql-analyst",
        instructions=(
            "Read-only SQL analytics server protected by an AST-level SQL firewall. "
            "Always inspect tables with `list_tables` and `describe_table` before writing "
            "analytical queries via `run_readonly_query`. Only SELECT and EXPLAIN queries "
            "are permitted."
        ),
    )

    @server.tool()
    def list_tables() -> list[dict[str, Any]]:
        """List all user tables in the database along with their exact row counts."""
        return db.list_tables()

    @server.tool()
    def describe_table(table_name: str) -> dict[str, Any]:
        """Return schema metadata (columns, types, nullability, PKs, FKs) for a table."""
        return db.describe_table(table_name)

    @server.tool()
    def sample_rows(table_name: str, limit: int = 5) -> dict[str, Any]:
        """Return safe preview rows from a table (clamped to 1..20 rows)."""
        return db.sample_rows(table_name, limit=limit)

    @server.tool()
    def run_readonly_query(sql: str) -> dict[str, Any]:
        """Validate a SQL query via the AST firewall and execute it in read-only mode.

        Returns structured JSON containing `columns`, `rows`, `row_count`,
        `truncated`, `execution_ms`, and `normalized_sql`.
        """
        return db.execute_readonly_query(sql)

    @server.tool()
    def explain_query(sql: str) -> dict[str, Any]:
        """Return the database execution plan for a validated read-only SELECT query."""
        return db.explain_query(sql)

    @server.resource("schema://overview")
    def schema_overview() -> str:
        """Markdown overview of every table, row count, and column in the database."""
        tables = db.list_tables()
        if not tables:
            return "# Database Schema Overview\n\nNo tables found."

        sections = ["# Database Schema Overview", ""]
        for entry in tables:
            schema = db.describe_table(entry["table_name"])
            col_summary = ", ".join(f"`{c['name']}` ({c['type']})" for c in schema["columns"])
            sections.append(
                f"- **`{schema['table_name']}`** ({schema['row_count']} rows): {col_summary}"
            )
        return "\n".join(sections)

    @server.resource("schema://table/{table_name}")
    def schema_table(table_name: str) -> str:
        """Detailed Markdown schema for a specific table."""
        schema = db.describe_table(table_name)
        return _format_table_markdown(schema)

    @server.prompt()
    def revenue_analysis(timeframe: str = "last 12 months") -> str:
        """Guided prompt template for analyzing MRR, churn, and invoice trends."""
        return (
            f"You are a Senior SaaS Data Analyst. Using the read-only MCP SQL tools, "
            f"analyze revenue performance for **{timeframe}**:\n\n"
            "1. Call `list_tables` and read `schema://overview` to verify table structures.\n"
            "2. Compute current active MRR broken down by `plan_name`, `billing_interval`, "
            "and customer `segment`.\n"
            "3. Analyze subscription churn: count and MRR of `canceled` subscriptions, "
            "plus any customers who upgraded from an earlier canceled subscription.\n"
            "4. Summarize monthly invoice trends by status (`paid`, `open`, `void`, "
            "`uncollectible`) and highlight overdue receivables.\n"
            "5. Present key metrics in Markdown tables and cite the exact SQL queries used.\n\n"
            "Remember: only read-only SELECT queries are permitted, and monetary columns "
            "stored in `*_cents` should be divided by 100.0 for USD display."
        )

    @server.prompt()
    def data_quality_audit(table_name: str = "all tables") -> str:
        """Guided prompt template for checking nulls, duplicates, and anomalies."""
        scope = "every table in the database" if table_name == "all tables" else f"`{table_name}`"
        return (
            f"You are a Staff Data Reliability Engineer. Perform a comprehensive read-only "
            f"data quality audit on {scope}:\n\n"
            "1. Call `list_tables` and `describe_table` to inspect schemas and foreign keys.\n"
            "2. Check NULL counts and NULL percentages across nullable columns.\n"
            "3. Check for duplicate business keys (e.g., emails, duplicate invoices per "
            "subscription/period, repeated event payloads).\n"
            "4. Verify referential integrity by checking for orphaned foreign key references.\n"
            "5. Identify numerical and temporal anomalies (negative amounts, extreme latency "
            "outliers, future timestamps, or `ended_at < started_at`).\n"
            "6. Return a prioritized remediation checklist ranked by severity."
        )

    return server


mcp = create_server()
