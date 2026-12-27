"""Security and normalization tests for the AST-based SQL firewall."""

from __future__ import annotations

import pytest

from mcp_sql_analyst.validator import SQLValidationError, validate_readonly_query


class TestValidQueries:
    def test_simple_select_injects_default_limit(self) -> None:
        result = validate_readonly_query("SELECT * FROM customers")
        assert result.limit_was_injected is True
        assert result.limit_was_clamped is False
        assert result.limit_applied == 100
        assert result.is_explain is False
        assert "LIMIT 100" in result.sql.upper()

    def test_select_with_existing_limit_preserved(self) -> None:
        result = validate_readonly_query("SELECT customer_id FROM customers LIMIT 15")
        assert result.limit_was_injected is False
        assert result.limit_was_clamped is False
        assert result.limit_applied == 15
        assert "LIMIT 15" in result.sql.upper()

    def test_join_and_aggregation_query(self) -> None:
        sql = """
        SELECT c.segment, COUNT(DISTINCT c.customer_id) AS customers, SUM(s.mrr_cents) AS mrr
        FROM customers c
        JOIN subscriptions s ON s.customer_id = c.customer_id
        WHERE s.status = 'active'
        GROUP BY c.segment
        ORDER BY mrr DESC
        """
        result = validate_readonly_query(sql)
        assert result.limit_applied == 100
        assert "JOIN" in result.sql.upper()
        assert "GROUP BY" in result.sql.upper()

    def test_cte_with_clause_allowed(self) -> None:
        sql = """
        WITH active_subs AS (
            SELECT customer_id, mrr_cents
            FROM subscriptions
            WHERE status = 'active'
        )
        SELECT customer_id, SUM(mrr_cents) AS total_mrr
        FROM active_subs
        GROUP BY customer_id
        """
        result = validate_readonly_query(sql)
        assert result.sql.upper().startswith("WITH")
        assert result.limit_was_injected is True

    def test_union_query_allowed(self) -> None:
        sql = "SELECT customer_id FROM customers UNION SELECT customer_id FROM subscriptions"
        result = validate_readonly_query(sql)
        assert "UNION" in result.sql.upper()
        assert result.limit_applied == 100

    def test_explain_select_allowed(self) -> None:
        result = validate_readonly_query("EXPLAIN SELECT * FROM customers")
        assert result.is_explain is True
        assert result.sql.upper().startswith("EXPLAIN QUERY PLAN")

    def test_explain_query_plan_sqlite_allowed(self) -> None:
        result = validate_readonly_query(
            "EXPLAIN QUERY PLAN SELECT * FROM invoices WHERE status = 'paid'"
        )
        assert result.is_explain is True
        assert "EXPLAIN QUERY PLAN" in result.sql.upper()

    def test_trailing_semicolon_allowed(self) -> None:
        result = validate_readonly_query("SELECT customer_id FROM customers;")
        assert result.limit_applied == 100


class TestLimitEnforcement:
    def test_clamps_limit_above_max(self) -> None:
        result = validate_readonly_query(
            "SELECT * FROM invoices LIMIT 50000",
            default_row_limit=50,
            max_row_limit=250,
        )
        assert result.limit_was_injected is False
        assert result.limit_was_clamped is True
        assert result.limit_applied == 250
        assert "LIMIT 250" in result.sql.upper()

    def test_clamps_limit_all_on_postgres(self) -> None:
        result = validate_readonly_query(
            "SELECT * FROM invoices LIMIT ALL",
            dialect="postgres",
            default_row_limit=50,
            max_row_limit=200,
        )
        assert result.limit_was_clamped is True
        assert result.limit_applied == 200
        assert "LIMIT 200" in result.sql.upper()

    def test_rejects_negative_limit(self) -> None:
        with pytest.raises(SQLValidationError, match="non-negative"):
            validate_readonly_query("SELECT * FROM customers LIMIT -5")

    def test_rejects_dynamic_limit_expression(self) -> None:
        with pytest.raises(SQLValidationError, match="integer literal"):
            validate_readonly_query("SELECT * FROM customers LIMIT (SELECT COUNT(*) FROM invoices)")


class TestBlockedQueries:
    @pytest.mark.parametrize(
        "malicious_sql",
        [
            "",
            "   ",
            "/* comment only */",
            "-- just a comment",
            ";;;",
            "DROP TABLE customers",
            "DELETE FROM customers WHERE customer_id = 1",
            "INSERT INTO customers (company_name) VALUES ('Evil Corp')",
            "UPDATE customers SET country = 'XX'",
            "ALTER TABLE customers ADD COLUMN hacked TEXT",
            "CREATE TABLE evil (id INT)",
            "TRUNCATE TABLE invoices",
            "REPLACE INTO customers (customer_id, company_name) VALUES (1, 'Evil')",
            "ATTACH DATABASE '/tmp/evil.db' AS evil",
            "DETACH DATABASE evil",
            "PRAGMA table_info(customers)",
            "PRAGMA writable_schema = ON",
            "VACUUM",
            "GRANT ALL ON customers TO public",
            "REVOKE SELECT ON customers FROM analyst",
            "SELECT 1; DROP TABLE customers",
            "SELECT * FROM customers; DELETE FROM invoices;",
            "WITH victim AS (DELETE FROM customers RETURNING *) SELECT * FROM victim",
            "WITH bad AS (INSERT INTO customers (company_name) VALUES ('X')) SELECT * FROM bad",
            "WITH bad AS (UPDATE customers SET country = 'ZZ') SELECT * FROM bad",
            "EXPLAIN DELETE FROM customers",
            "EXPLAIN DROP TABLE invoices",
            "EXPLAIN ANALYZE SELECT * FROM customers",
            "SELECT load_extension('evil.so')",
        ],
    )
    def test_blocks_unsafe_sql(self, malicious_sql: str) -> None:
        with pytest.raises(SQLValidationError):
            validate_readonly_query(malicious_sql)

    def test_blocks_select_into_postgres(self) -> None:
        with pytest.raises(SQLValidationError):
            validate_readonly_query("SELECT * INTO hacked_table FROM customers", dialect="postgres")

    def test_blocks_for_update_postgres(self) -> None:
        with pytest.raises(SQLValidationError):
            validate_readonly_query(
                "SELECT * FROM customers FOR UPDATE",
                dialect="postgres",
            )

    def test_blocks_pg_sleep_postgres(self) -> None:
        with pytest.raises(SQLValidationError, match="function"):
            validate_readonly_query("SELECT pg_sleep(60)", dialect="postgres")

    def test_blocks_nested_explain_when_disallowed(self) -> None:
        with pytest.raises(SQLValidationError):
            validate_readonly_query("EXPLAIN SELECT * FROM customers", allow_explain=False)
