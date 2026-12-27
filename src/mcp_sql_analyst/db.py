"""Read-only database adapters for SQLite (default) and PostgreSQL (optional)."""

from __future__ import annotations

import sqlite3
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any
from urllib.parse import quote

from mcp_sql_analyst.config import Settings
from mcp_sql_analyst.validator import SQLValidationError, validate_readonly_query


class QueryTimeoutError(TimeoutError):
    """Raised when a database query exceeds the configured timeout."""


class TableNotFoundError(ValueError):
    """Raised when a requested table does not exist in the database."""


def _json_safe(value: Any) -> Any:
    """Convert common database values into JSON-serializable primitives."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def _quote_ident(name: str) -> str:
    """Safely double-quote an already-validated SQL identifier."""
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


class DatabaseAdapter(ABC):
    """Abstract interface for read-only analytical database adapters."""

    dialect: str
    default_row_limit: int
    max_row_limit: int
    query_timeout_seconds: int

    def __init__(
        self,
        *,
        default_row_limit: int = 100,
        max_row_limit: int = 1000,
        query_timeout_seconds: int = 10,
    ) -> None:
        self.default_row_limit = default_row_limit
        self.max_row_limit = max_row_limit
        self.query_timeout_seconds = query_timeout_seconds

    @abstractmethod
    def list_tables(self) -> list[dict[str, Any]]:
        """Return available tables and their row counts."""

    @abstractmethod
    def describe_table(self, table_name: str) -> dict[str, Any]:
        """Return columns, types, nullability, primary keys, and foreign keys."""

    @abstractmethod
    def sample_rows(self, table_name: str, limit: int = 5) -> dict[str, Any]:
        """Return up to 20 preview rows from a validated table."""

    @abstractmethod
    def execute_readonly_query(self, sql: str) -> dict[str, Any]:
        """Validate via AST firewall and run a read-only SQL query."""

    @abstractmethod
    def explain_query(self, sql: str) -> dict[str, Any]:
        """Return the execution plan for a validated read-only query."""

    def _validate_table_name(self, table_name: str) -> str:
        """Verify table_name matches an existing table exactly (prevents injection)."""
        valid_tables = {item["table_name"] for item in self.list_tables()}
        if table_name not in valid_tables:
            available = ", ".join(sorted(valid_tables)) or "(none)"
            raise TableNotFoundError(
                f"Unknown table {table_name!r}. Available tables: {available}."
            )
        return table_name


class SQLiteAdapter(DatabaseAdapter):
    """Read-only SQLite adapter using URI `mode=ro` and a progress-handler timeout."""

    dialect = "sqlite"

    def __init__(
        self,
        db_path: Path | str,
        *,
        default_row_limit: int = 100,
        max_row_limit: int = 1000,
        query_timeout_seconds: int = 10,
    ) -> None:
        super().__init__(
            default_row_limit=default_row_limit,
            max_row_limit=max_row_limit,
            query_timeout_seconds=query_timeout_seconds,
        )
        self.db_path = Path(db_path).expanduser().resolve()

    def _connect_readonly(self) -> sqlite3.Connection:
        if not self.db_path.exists():
            raise FileNotFoundError(
                f"SQLite database not found at {self.db_path}. "
                "Generate the demo database with: python scripts/seed_demo_db.py"
            )
        posix_path = self.db_path.as_posix()
        # Preserve drive letters on Windows (file:///C:/...) while safely encoding spaces/chars
        if not posix_path.startswith("/"):
            uri = f"file:///{quote(posix_path, safe='/:')}?mode=ro"
        else:
            uri = f"file://{quote(posix_path, safe='/:')}?mode=ro"

        conn = sqlite3.connect(uri, uri=True, timeout=self.query_timeout_seconds)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")

        deadline = time.monotonic() + self.query_timeout_seconds

        def _progress_handler() -> int:
            return 1 if time.monotonic() >= deadline else 0

        conn.set_progress_handler(_progress_handler, 10_000)
        return conn

    def _run_sqlite_query(self, sql: str) -> tuple[list[str], list[list[Any]], float]:
        start = time.perf_counter()
        conn = self._connect_readonly()
        try:
            cursor = conn.execute(sql)
            columns = [desc[0] for desc in (cursor.description or ())]
            rows = [[_json_safe(val) for val in row] for row in cursor.fetchall()]
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc).lower():
                raise QueryTimeoutError(
                    f"Query exceeded timeout of {self.query_timeout_seconds} seconds."
                ) from exc
            raise
        finally:
            conn.close()
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        return columns, rows, elapsed_ms

    def list_tables(self) -> list[dict[str, Any]]:
        conn = self._connect_readonly()
        try:
            table_names = [
                row["name"]
                for row in conn.execute(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                    ORDER BY name
                    """
                ).fetchall()
            ]
            results: list[dict[str, Any]] = []
            for name in table_names:
                count = conn.execute(f"SELECT COUNT(*) FROM {_quote_ident(name)}").fetchone()[0]
                results.append({"table_name": name, "row_count": int(count)})
            return results
        finally:
            conn.close()

    def describe_table(self, table_name: str) -> dict[str, Any]:
        safe_name = self._validate_table_name(table_name)
        conn = self._connect_readonly()
        try:
            quoted = _quote_ident(safe_name)
            col_rows = conn.execute(f"PRAGMA table_info({quoted})").fetchall()
            fk_rows = conn.execute(f"PRAGMA foreign_key_list({quoted})").fetchall()
            count = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]

            columns = [
                {
                    "name": row["name"],
                    "type": row["type"] or "ANY",
                    "nullable": not bool(row["notnull"]),
                    "default_value": row["dflt_value"],
                    "primary_key": bool(row["pk"]),
                }
                for row in col_rows
            ]
            foreign_keys = [
                {
                    "column": row["from"],
                    "references_table": row["table"],
                    "references_column": row["to"],
                }
                for row in fk_rows
            ]
            return {
                "table_name": safe_name,
                "row_count": int(count),
                "columns": columns,
                "primary_keys": [c["name"] for c in columns if c["primary_key"]],
                "foreign_keys": foreign_keys,
            }
        finally:
            conn.close()

    def sample_rows(self, table_name: str, limit: int = 5) -> dict[str, Any]:
        safe_name = self._validate_table_name(table_name)
        clamped_limit = max(1, min(int(limit), 20))
        sql = f"SELECT * FROM {_quote_ident(safe_name)} LIMIT {clamped_limit}"
        columns, rows, elapsed_ms = self._run_sqlite_query(sql)
        return {
            "table_name": safe_name,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "execution_ms": elapsed_ms,
        }

    def execute_readonly_query(self, sql: str) -> dict[str, Any]:
        validated = validate_readonly_query(
            sql,
            dialect=self.dialect,
            default_row_limit=self.default_row_limit,
            max_row_limit=self.max_row_limit,
            allow_explain=True,
        )
        columns, rows, elapsed_ms = self._run_sqlite_query(validated.sql)
        truncated = bool(
            not validated.is_explain
            and validated.limit_applied is not None
            and len(rows) >= validated.limit_applied
        )
        return {
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
            "execution_ms": elapsed_ms,
            "normalized_sql": validated.sql,
        }

    def explain_query(self, sql: str) -> dict[str, Any]:
        validated = validate_readonly_query(
            sql,
            dialect=self.dialect,
            default_row_limit=self.default_row_limit,
            max_row_limit=self.max_row_limit,
            allow_explain=False,
        )
        explain_sql = f"EXPLAIN QUERY PLAN {validated.sql}"
        columns, rows, elapsed_ms = self._run_sqlite_query(explain_sql)
        plan = [dict(zip(columns, row, strict=False)) for row in rows]
        return {
            "normalized_sql": validated.sql,
            "plan": plan,
            "execution_ms": elapsed_ms,
        }


class PostgresAdapter(DatabaseAdapter):
    """Read-only PostgreSQL adapter using `SET TRANSACTION READ ONLY` and statement_timeout."""

    dialect = "postgres"

    def __init__(
        self,
        dsn: str,
        *,
        default_row_limit: int = 100,
        max_row_limit: int = 1000,
        query_timeout_seconds: int = 10,
    ) -> None:
        super().__init__(
            default_row_limit=default_row_limit,
            max_row_limit=max_row_limit,
            query_timeout_seconds=query_timeout_seconds,
        )
        self.dsn = dsn

    def _connect(self) -> Any:
        try:
            import psycopg
        except ImportError as exc:
            raise ImportError(
                "PostgreSQL support requires the optional extra. "
                'Install with: pip install -e ".[postgres]"'
            ) from exc
        return psycopg.connect(self.dsn, autocommit=False)

    def _run_pg_query(self, sql: str, params: tuple[Any, ...] = ()) -> tuple[
        list[str], list[list[Any]], float
    ]:
        start = time.perf_counter()
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                timeout_ms = int(self.query_timeout_seconds * 1000)
                cur.execute(f"SET LOCAL statement_timeout = {timeout_ms}")
                cur.execute(sql, params)
                columns = [desc.name for desc in (cur.description or ())]
                rows = [[_json_safe(val) for val in row] for row in cur.fetchall()]
        except Exception as exc:
            msg = str(exc).lower()
            if "statement timeout" in msg or "querycanceled" in type(exc).__name__.lower():
                raise QueryTimeoutError(
                    f"Query exceeded timeout of {self.query_timeout_seconds} seconds."
                ) from exc
            raise
        finally:
            conn.rollback()
            conn.close()
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        return columns, rows, elapsed_ms

    def list_tables(self) -> list[dict[str, Any]]:
        _, rows, _ = self._run_pg_query(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
            ORDER BY table_name
            """
        )
        results: list[dict[str, Any]] = []
        for (name,) in rows:
            _, count_rows, _ = self._run_pg_query(f"SELECT COUNT(*) FROM {_quote_ident(name)}")
            results.append({"table_name": name, "row_count": int(count_rows[0][0])})
        return results

    def describe_table(self, table_name: str) -> dict[str, Any]:
        safe_name = self._validate_table_name(table_name)
        _, col_rows, _ = self._run_pg_query(
            """
            SELECT column_name, data_type, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = %s
            ORDER BY ordinal_position
            """,
            (safe_name,),
        )
        _, pk_rows, _ = self._run_pg_query(
            """
            SELECT kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema = kcu.table_schema
            WHERE tc.constraint_type = 'PRIMARY KEY'
              AND tc.table_schema = 'public'
              AND tc.table_name = %s
            """,
            (safe_name,),
        )
        _, fk_rows, _ = self._run_pg_query(
            """
            SELECT kcu.column_name, ccu.table_name, ccu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema = kcu.table_schema
            JOIN information_schema.constraint_column_usage ccu
              ON tc.constraint_name = ccu.constraint_name
             AND tc.table_schema = ccu.table_schema
            WHERE tc.constraint_type = 'FOREIGN KEY'
              AND tc.table_schema = 'public'
              AND tc.table_name = %s
            """,
            (safe_name,),
        )
        _, count_rows, _ = self._run_pg_query(f"SELECT COUNT(*) FROM {_quote_ident(safe_name)}")
        pk_set = {row[0] for row in pk_rows}
        columns = [
            {
                "name": col_name,
                "type": data_type,
                "nullable": is_nullable == "YES",
                "default_value": default_val,
                "primary_key": col_name in pk_set,
            }
            for col_name, data_type, is_nullable, default_val in col_rows
        ]
        foreign_keys = [
            {
                "column": col,
                "references_table": ref_table,
                "references_column": ref_col,
            }
            for col, ref_table, ref_col in fk_rows
        ]
        return {
            "table_name": safe_name,
            "row_count": int(count_rows[0][0]),
            "columns": columns,
            "primary_keys": sorted(pk_set),
            "foreign_keys": foreign_keys,
        }

    def sample_rows(self, table_name: str, limit: int = 5) -> dict[str, Any]:
        safe_name = self._validate_table_name(table_name)
        clamped_limit = max(1, min(int(limit), 20))
        sql = f"SELECT * FROM {_quote_ident(safe_name)} LIMIT {clamped_limit}"
        columns, rows, elapsed_ms = self._run_pg_query(sql)
        return {
            "table_name": safe_name,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "execution_ms": elapsed_ms,
        }

    def execute_readonly_query(self, sql: str) -> dict[str, Any]:
        validated = validate_readonly_query(
            sql,
            dialect=self.dialect,
            default_row_limit=self.default_row_limit,
            max_row_limit=self.max_row_limit,
            allow_explain=True,
        )
        columns, rows, elapsed_ms = self._run_pg_query(validated.sql)
        truncated = bool(
            not validated.is_explain
            and validated.limit_applied is not None
            and len(rows) >= validated.limit_applied
        )
        return {
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
            "execution_ms": elapsed_ms,
            "normalized_sql": validated.sql,
        }

    def explain_query(self, sql: str) -> dict[str, Any]:
        validated = validate_readonly_query(
            sql,
            dialect=self.dialect,
            default_row_limit=self.default_row_limit,
            max_row_limit=self.max_row_limit,
            allow_explain=False,
        )
        explain_sql = f"EXPLAIN {validated.sql}"
        columns, rows, elapsed_ms = self._run_pg_query(explain_sql)
        plan = [dict(zip(columns, row, strict=False)) for row in rows]
        return {
            "normalized_sql": validated.sql,
            "plan": plan,
            "execution_ms": elapsed_ms,
        }


def create_adapter(settings: Settings) -> DatabaseAdapter:
    """Instantiate the appropriate read-only DatabaseAdapter for the given settings."""
    if settings.dialect == "sqlite":
        return SQLiteAdapter(
            db_path=settings.sqlite_path,
            default_row_limit=settings.default_row_limit,
            max_row_limit=settings.max_row_limit,
            query_timeout_seconds=settings.query_timeout_seconds,
        )
    if settings.dialect == "postgres":
        return PostgresAdapter(
            dsn=settings.database_url,
            default_row_limit=settings.default_row_limit,
            max_row_limit=settings.max_row_limit,
            query_timeout_seconds=settings.query_timeout_seconds,
        )
    raise SQLValidationError(f"Unsupported database dialect: {settings.dialect!r}")
