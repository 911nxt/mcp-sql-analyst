# mcp-sql-analyst

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-FastMCP-111827)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E.svg)](LICENSE)
[![CI](https://github.com/911nxt/mcp-sql-analyst/actions/workflows/ci.yml/badge.svg)](https://github.com/911nxt/mcp-sql-analyst/actions/workflows/ci.yml)

A secure, read-only **Model Context Protocol (MCP)** server in Python that lets AI agents explore database schemas and run analytical SQL queries safely against **SQLite** (zero-setup default) and **PostgreSQL** (optional extra), guarded by a strict **`sqlglot` AST-level SQL firewall**.

---

## Architecture

```mermaid
flowchart LR
    Agent["AI Agent\n(Claude / Cursor / Antigravity)"] --> Server["MCP Server\n(FastMCP)"]
    Server --> Validator["AST SQL Validator\n(sqlglot)"]
    Validator -->|"Valid SELECT / EXPLAIN\nwith clamped LIMIT"| Adapter["Read-Only DB Adapter\n(SQLite mode=ro / Postgres RO)"]
    Validator -->|"DDL / DML / Stacked /\nUnsafe Function"| Blocked["SQLValidationError"]
    Adapter --> Result["Structured JSON Result\n(columns, rows, row_count,\ntruncated, execution_ms, normalized_sql)"]
    Result --> Server
    Blocked --> Server
```

---

## Defense-in-Depth Security Layers

| Layer | Mechanism | Protection Provided |
| --- | --- | --- |
| **1. AST SQL Firewall** | `sqlglot` parses every query and walks the full AST (including CTEs & subqueries). | Rejects empty/comment-only SQL, stacked queries (`;`), DDL/DML (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `TRUNCATE`, `REPLACE`, `ATTACH`, `DETACH`, `PRAGMA`, `VACUUM`, `GRANT`, `REVOKE`), `SELECT ... INTO`, `FOR UPDATE`, `EXPLAIN ANALYZE`, and dangerous functions (`load_extension`, `pg_sleep`, `dblink`, etc.). |
| **2. Read-Only DB Mode** | SQLite URI `file:...?mode=ro` + `PRAGMA query_only = ON`; PostgreSQL `SET TRANSACTION READ ONLY` + rollback. | Prevents writes even if an unexpected query somehow bypassed the validator. |
| **3. Automatic Row Clamping** | Injects `LIMIT <DEFAULT_ROW_LIMIT>` when omitted; clamps larger values and `LIMIT ALL` to `MAX_ROW_LIMIT`. | Protects agent context windows and database memory from unbounded result sets. |
| **4. Query Timeout** | SQLite `set_progress_handler` deadline; PostgreSQL `SET LOCAL statement_timeout`. | Terminates runaway joins, recursive CTEs, or accidental full scans cleanly. |
| **5. Identifier Allowlisting** | `describe_table` and `sample_rows` validate `table_name` against existing schema tables before quoting. | Eliminates SQL injection via metadata inspection tools. |

---

## MCP Primitives

### Tools
| Tool | Description |
| --- | --- |
| `list_tables()` | Returns all user tables and their exact row counts. |
| `describe_table(table_name)` | Returns columns, types, nullability, defaults, primary keys, and foreign keys. |
| `sample_rows(table_name, limit=5)` | Returns safe preview rows (clamped to `1..20`). |
| `run_readonly_query(sql)` | Validates SQL via the AST firewall, executes read-only, and returns structured JSON (`columns`, `rows`, `row_count`, `truncated`, `execution_ms`, `normalized_sql`). |
| `explain_query(sql)` | Returns the query execution plan safely (`EXPLAIN QUERY PLAN` on SQLite, `EXPLAIN` on PostgreSQL). |

### Resources
- `schema://overview` — Markdown summary of every table, row count, and column.
- `schema://table/{table_name}` — Detailed Markdown schema table including primary and foreign keys.

### Prompts
- `revenue_analysis(timeframe="last 12 months")` — Guided analysis template for MRR, churn, plan mix, and invoice trends.
- `data_quality_audit(table_name="all tables")` — Guided reliability audit for NULL rates, duplicates, orphan keys, and outliers.

---

## Quickstart

### 1. Clone & install

```bash
git clone https://github.com/911nxt/mcp-sql-analyst.git
cd mcp-sql-analyst

python -m venv .venv
# Windows (PowerShell):
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -e ".[dev]"
# Optional PostgreSQL driver:
# pip install -e ".[postgres,dev]"
```

### 2. Seed the demo SaaS database

```bash
python scripts/seed_demo_db.py
```

This deterministically generates `data/demo_saas.db` (**761 total rows**) with four relational tables: `customers` (40), `subscriptions` (48), `invoices` (353), and `product_events` (320)—including realistic MRR, upgrades, churn, unpaid invoices, latency outliers, and deliberate NULL values for data quality audits.

### 3. Configure environment (optional)

Copy `.env.example` to `.env` to override defaults:

```env
DATABASE_URL=sqlite:///data/demo_saas.db
DEFAULT_ROW_LIMIT=100
MAX_ROW_LIMIT=1000
QUERY_TIMEOUT_SECONDS=10
```

### 4. Run the MCP server

```bash
python -m mcp_sql_analyst
```

By default the server communicates over `stdio` transport (also supports `--transport sse` and `--transport streamable-http`).

### 5. Run linting & tests

```bash
ruff check .
pytest -v
```

---

## MCP Client Configuration

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "mcp-sql-analyst": {
      "command": "/path/to/mcp-sql-analyst/.venv/bin/python",
      "args": ["-m", "mcp_sql_analyst"],
      "env": {
        "DATABASE_URL": "sqlite:////path/to/mcp-sql-analyst/data/demo_saas.db",
        "DEFAULT_ROW_LIMIT": "100",
        "MAX_ROW_LIMIT": "1000",
        "QUERY_TIMEOUT_SECONDS": "10"
      }
    }
  }
}
```

### Cursor (`.cursor/mcp.json`) / Antigravity (`mcp_config.json`)

On Windows, point `command` to `.venv\\Scripts\\python.exe` and use forward slashes in the SQLite URL:

```json
{
  "mcpServers": {
    "mcp-sql-analyst": {
      "command": "C:/path/to/mcp-sql-analyst/.venv/Scripts/python.exe",
      "args": ["-m", "mcp_sql_analyst"],
      "env": {
        "DATABASE_URL": "sqlite:///C:/path/to/mcp-sql-analyst/data/demo_saas.db",
        "DEFAULT_ROW_LIMIT": "100",
        "MAX_ROW_LIMIT": "1000",
        "QUERY_TIMEOUT_SECONDS": "10"
      }
    }
  }
}
```

For **PostgreSQL**, swap `DATABASE_URL` to a read-only database role:

```json
"DATABASE_URL": "postgresql://readonly_user:password@localhost:5432/analytics"
```

---

## Example Analytical Questions

Once connected, ask your AI agent questions like:

1. **Revenue & MRR:** *"What is our total active MRR in USD broken down by plan and customer segment?"*
2. **Churn & Expansion:** *"Which customers canceled an earlier starter subscription before upgrading to a higher tier?"*
3. **Invoice Health:** *"Show monthly invoice revenue by status (`paid`, `open`, `void`, `uncollectible`) and list accounts with open past-due invoices."*
4. **Product Usage:** *"Which `query_executed` events exceeded 4.5 seconds, and which customers experienced the slowest queries?"*
5. **Data Quality:** *"Run the `data_quality_audit` prompt across all tables to identify missing industries, NULL durations, and referential integrity."*
6. **Guardrail Check:** *"Verify safety by attempting to run `DELETE FROM customers` or `SELECT 1; DROP TABLE invoices`."*

---

## License

MIT © 2026 [911nxt](https://github.com/911nxt)
