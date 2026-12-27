"""mcp-sql-analyst: Read-only MCP server with AST-based SQL guardrails."""

from mcp_sql_analyst.config import Settings, get_settings
from mcp_sql_analyst.validator import SQLValidationError, ValidatedQuery, validate_readonly_query

__all__ = [
    "SQLValidationError",
    "Settings",
    "ValidatedQuery",
    "get_settings",
    "validate_readonly_query",
]
__version__ = "0.1.0"
