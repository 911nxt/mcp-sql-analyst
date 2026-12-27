"""Integration tests for the read-only SQLite adapter."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mcp_sql_analyst.config import Settings
from mcp_sql_analyst.db import (
    PostgresAdapter,
    SQLiteAdapter,
    TableNotFoundError,
    create_adapter,
)
from mcp_sql_analyst.validator import SQLValidationError


def test_list_tables_returns_expected_saas_tables(sqlite_adapter: SQLiteAdapter) -> None:
    tables = sqlite_adapter.list_tables()
    names = [t["table_name"] for t in tables]
    assert names == ["customers", "invoices", "product_events", "subscriptions"]
    total_rows = sum(t["row_count"] for t in tables)
    assert total_rows >= 400


def test_describe_table_includes_columns_pk_and_fks(sqlite_adapter: SQLiteAdapter) -> None:
    schema = sqlite_adapter.describe_table("invoices")
    assert schema["table_name"] == "invoices"
    assert schema["primary_keys"] == ["invoice_id"]
    col_names = [c["name"] for c in schema["columns"]]
    assert "amount_cents" in col_names
    assert "status" in col_names
    fk_targets = {(fk["column"], fk["references_table"]) for fk in schema["foreign_keys"]}
    assert ("customer_id", "customers") in fk_targets
    assert ("subscription_id", "subscriptions") in fk_targets


def test_describe_table_rejects_unknown_or_injected_names(sqlite_adapter: SQLiteAdapter) -> None:
    with pytest.raises(TableNotFoundError):
        sqlite_adapter.describe_table("customers; DROP TABLE invoices")


def test_sample_rows_clamps_limit_to_20(sqlite_adapter: SQLiteAdapter) -> None:
    sample = sqlite_adapter.sample_rows("product_events", limit=500)
    assert sample["row_count"] == 20
    assert len(sample["rows"]) == 20
    assert "event_name" in sample["columns"]


def test_execute_readonly_query_returns_structured_payload(sqlite_adapter: SQLiteAdapter) -> None:
    result = sqlite_adapter.execute_readonly_query(
        "SELECT plan_name, COUNT(*) AS sub_count FROM subscriptions GROUP BY plan_name"
    )
    assert result["columns"] == ["plan_name", "sub_count"]
    assert result["row_count"] >= 1
    assert isinstance(result["execution_ms"], float)
    assert result["truncated"] is False
    assert "LIMIT 100" in result["normalized_sql"].upper()


def test_execute_readonly_query_reports_truncation(sqlite_adapter: SQLiteAdapter) -> None:
    result = sqlite_adapter.execute_readonly_query("SELECT event_id FROM product_events")
    assert result["row_count"] == 100
    assert result["truncated"] is True


def test_execute_readonly_query_blocks_writes(sqlite_adapter: SQLiteAdapter) -> None:
    with pytest.raises(SQLValidationError):
        sqlite_adapter.execute_readonly_query("DELETE FROM customers WHERE customer_id = 1")


def test_explain_query_returns_execution_plan(sqlite_adapter: SQLiteAdapter) -> None:
    plan_result = sqlite_adapter.explain_query(
        "SELECT * FROM subscriptions WHERE status = 'active'"
    )
    assert len(plan_result["plan"]) >= 1
    assert "normalized_sql" in plan_result
    assert isinstance(plan_result["execution_ms"], float)


def test_sqlite_connection_enforces_readonly_at_driver_level(sqlite_adapter: SQLiteAdapter) -> None:
    conn = sqlite_adapter._connect_readonly()
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM customers WHERE customer_id = 1")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("CREATE TABLE hacked (id INTEGER)")
    finally:
        conn.close()


def test_missing_database_raises_helpful_error(tmp_path: Path) -> None:
    adapter = SQLiteAdapter(db_path=tmp_path / "does_not_exist.db")
    with pytest.raises(FileNotFoundError, match="seed_demo_db.py"):
        adapter.list_tables()


def test_create_adapter_selects_postgres_for_postgres_url() -> None:
    settings = Settings(database_url="postgresql://user:pass@localhost:5432/analytics")
    adapter = create_adapter(settings)
    assert isinstance(adapter, PostgresAdapter)
    assert adapter.dialect == "postgres"
