"""Strict AST-based read-only SQL firewall powered by sqlglot."""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError


class SQLValidationError(ValueError):
    """Raised when a SQL statement violates the read-only security policy."""


@dataclass(frozen=True, slots=True)
class ValidatedQuery:
    """Result of validating and normalizing a SQL query."""

    sql: str
    is_explain: bool
    limit_applied: int | None
    limit_was_injected: bool
    limit_was_clamped: bool


_ALLOWED_ROOT_TYPES: tuple[type[exp.Expression], ...] = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
)

# Build the forbidden AST expression tuple dynamically to stay compatible
# across sqlglot versions while catching every DDL/DML/admin expression node.
_FORBIDDEN_NODE_NAMES: tuple[str, ...] = (
    "Insert",
    "Update",
    "Delete",
    "Drop",
    "Alter",
    "AlterColumn",
    "AlterIndex",
    "AlterRename",
    "AlterSet",
    "Create",
    "TruncateTable",
    "Merge",
    "Grant",
    "Revoke",
    "Pragma",
    "Attach",
    "Detach",
    "Vacuum",
    "Command",
    "Set",
    "Transaction",
    "Commit",
    "Rollback",
    "Savepoint",
    "LoadData",
    "Copy",
    "Into",
    "Lock",
    "Refresh",
    "Analyze",
    "Use",
    "Kill",
    "Cache",
    "Uncache",
    "Replace",
)

_FORBIDDEN_NODE_TYPES: tuple[type[exp.Expression], ...] = tuple(
    cls
    for name in _FORBIDDEN_NODE_NAMES
    if isinstance((cls := getattr(exp, name, None)), type) and issubclass(cls, exp.Expression)
)

# High-risk functions that can access the filesystem, execute OS commands,
# terminate sessions, or cause denial-of-service.
_FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset(
    {
        "load_extension",
        "sqlite_load_extension",
        "readfile",
        "writefile",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_write_file",
        "pg_ls_dir",
        "pg_stat_file",
        "pg_execute_server_program",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_sleep",
        "pg_reload_conf",
        "dblink",
        "dblink_exec",
        "lo_import",
        "lo_export",
    }
)

_SQL_EXPLAIN_PREFIX_RE = re.compile(
    r"^\s*EXPLAIN(?:\s+(?:QUERY\s+PLAN|ANALYZE|VERBOSE|\([^)]*\)))?\s+(.+)$",
    re.IGNORECASE | re.DOTALL,
)

# Strip comments only to detect empty/comment-only payloads and keyword checks
# where sqlglot may collapse unparseable tokens into empty strings.
_COMMENT_STRIP_RE = re.compile(r"(--[^\n]*|/\*[\s\S]*?\*/)")
_NEGATIVE_LIMIT_RE = re.compile(r"\bLIMIT\s+-\s*\d+", re.IGNORECASE)

_FORBIDDEN_LEADING_KEYWORDS = (
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "CREATE",
    "TRUNCATE",
    "REPLACE",
    "ATTACH",
    "DETACH",
    "PRAGMA",
    "VACUUM",
    "GRANT",
    "REVOKE",
    "MERGE",
    "COPY",
    "CALL",
    "EXEC",
    "EXECUTE",
    "REINDEX",
)


def _strip_comments(sql: str) -> str:
    return _COMMENT_STRIP_RE.sub(" ", sql).strip()


def _parse_single_statement(sql: str, dialect: str) -> exp.Expression:
    """Parse SQL and guarantee exactly one non-empty statement."""
    cleaned = _strip_comments(sql)
    if not cleaned or not cleaned.rstrip(";").strip():
        raise SQLValidationError("Query cannot be empty.")

    try:
        statements = sqlglot.parse(sql, read=dialect)
    except (ParseError, TokenError) as exc:
        raise SQLValidationError(f"SQL syntax error: {exc}") from exc

    non_empty = [stmt for stmt in statements if stmt is not None]
    if not non_empty:
        raise SQLValidationError("Query cannot be empty.")
    if len(non_empty) > 1:
        raise SQLValidationError(
            "Multiple/stacked SQL statements are forbidden. Submit exactly one query."
        )
    return non_empty[0]


def _check_ast_safety(node: exp.Expression) -> None:
    """Walk the full AST (including CTEs and subqueries) and reject unsafe nodes."""
    for child in node.walk():
        if isinstance(child, _FORBIDDEN_NODE_TYPES):
            node_name = child.__class__.__name__
            raise SQLValidationError(
                f"Disallowed SQL operation detected in query AST: {node_name}."
            )

        if isinstance(child, exp.Func):
            func_name = (
                child.name.lower()
                if isinstance(child, exp.Anonymous)
                else child.sql_name().lower()
            )
            if func_name in _FORBIDDEN_FUNCTIONS:
                raise SQLValidationError(f"Disallowed SQL function call: {func_name}.")

    # Block SELECT ... FOR UPDATE / FOR SHARE row locking
    if node.args.get("locks"):
        raise SQLValidationError("Row-locking clauses (FOR UPDATE / FOR SHARE) are forbidden.")


def _apply_limit(
    query: exp.Expression,
    default_row_limit: int,
    max_row_limit: int,
    raw_sql: str = "",
) -> tuple[int, bool, bool]:
    """Ensure the query has a LIMIT <= max_row_limit.

    Returns (limit_applied, was_injected, was_clamped).
    """
    existing_limit = query.args.get("limit")

    if existing_limit is None:
        query.set("limit", exp.Limit(expression=exp.Literal.number(default_row_limit)))
        return default_row_limit, True, False

    if not isinstance(existing_limit, exp.Limit):
        raise SQLValidationError("Unsupported LIMIT clause format.")

    limit_expr = existing_limit.expression
    if isinstance(limit_expr, exp.Var) and limit_expr.name.upper() == "ALL":
        # sqlglot normalizes SQLite negative limits (e.g. `LIMIT -5`) to `LIMIT ALL`.
        if raw_sql and _NEGATIVE_LIMIT_RE.search(raw_sql):
            raise SQLValidationError("LIMIT must be a non-negative integer.")
        query.set("limit", exp.Limit(expression=exp.Literal.number(max_row_limit)))
        return max_row_limit, False, True

    if isinstance(limit_expr, exp.Literal) and limit_expr.is_int:
        value = int(limit_expr.this)
        if value < 0:
            raise SQLValidationError("LIMIT must be a non-negative integer.")
        if value > max_row_limit:
            query.set("limit", exp.Limit(expression=exp.Literal.number(max_row_limit)))
            return max_row_limit, False, True
        return value, False, False

    if isinstance(limit_expr, exp.Neg):
        raise SQLValidationError("LIMIT must be a non-negative integer.")

    raise SQLValidationError(
        "LIMIT must be a positive integer literal (dynamic LIMIT expressions are forbidden)."
    )


def validate_readonly_query(
    sql: str,
    *,
    dialect: str = "sqlite",
    default_row_limit: int = 100,
    max_row_limit: int = 1000,
    allow_explain: bool = True,
) -> ValidatedQuery:
    """Validate that `sql` is a safe read-only query and enforce row limits.

    Only single-statement `SELECT` (including CTEs with `WITH` and set operations
    like `UNION`/`INTERSECT`/`EXCEPT`) and optionally `EXPLAIN` over a valid
    read-only `SELECT` are permitted.
    """
    if default_row_limit < 1 or max_row_limit < 1 or default_row_limit > max_row_limit:
        raise ValueError("Invalid row limits: require 1 <= default_row_limit <= max_row_limit.")

    if not isinstance(sql, str):
        raise SQLValidationError("SQL query must be a string.")

    stripped = _strip_comments(sql)
    if not stripped or not stripped.rstrip(";").strip():
        raise SQLValidationError("Query cannot be empty.")

    # Fast check for stacked statements even before sqlglot handles dialect quirks
    first_token = stripped.lstrip("(").split(None, 1)[0].rstrip(";").upper()
    if first_token in _FORBIDDEN_LEADING_KEYWORDS:
        raise SQLValidationError(f"Disallowed SQL statement: {first_token} is forbidden.")

    # Handle EXPLAIN [QUERY PLAN] explicitly because SQLite's `EXPLAIN QUERY PLAN`
    # parses as an opaque Command node in some sqlglot versions.
    is_explain = False
    target_sql = sql
    explain_match = _SQL_EXPLAIN_PREFIX_RE.match(stripped)
    if explain_match is not None:
        if not allow_explain:
            raise SQLValidationError("Nested or redundant EXPLAIN is not allowed here.")
        if "ANALYZE" in stripped[: explain_match.start(1)].upper():
            raise SQLValidationError("EXPLAIN ANALYZE is forbidden because it executes the query.")
        is_explain = True
        target_sql = explain_match.group(1)

    statement = _parse_single_statement(target_sql, dialect=dialect)

    # Also handle cases where sqlglot parsed EXPLAIN directly into exp.Explain
    explain_cls = getattr(exp, "Explain", None)
    if isinstance(explain_cls, type) and isinstance(statement, explain_cls):
        if not allow_explain:
            raise SQLValidationError("Nested or redundant EXPLAIN is not allowed here.")
        inner = statement.this
        if inner is None:
            raise SQLValidationError("EXPLAIN statement is missing an inner query.")
        is_explain = True
        statement = inner

    if not isinstance(statement, _ALLOWED_ROOT_TYPES):
        raise SQLValidationError(
            f"Only read-only SELECT and EXPLAIN queries are allowed "
            f"(got {statement.__class__.__name__})."
        )

    _check_ast_safety(statement)

    limit_applied, was_injected, was_clamped = _apply_limit(
        statement,
        default_row_limit=default_row_limit,
        max_row_limit=max_row_limit,
        raw_sql=stripped,
    )

    rendered_inner = statement.sql(dialect=dialect)
    if is_explain:
        explain_prefix = "EXPLAIN QUERY PLAN" if dialect == "sqlite" else "EXPLAIN"
        rendered = f"{explain_prefix} {rendered_inner}"
    else:
        rendered = rendered_inner

    return ValidatedQuery(
        sql=rendered,
        is_explain=is_explain,
        limit_applied=limit_applied,
        limit_was_injected=was_injected,
        limit_was_clamped=was_clamped,
    )
