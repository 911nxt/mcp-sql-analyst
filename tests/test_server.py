"""End-to-end tests for FastMCP tools, resources, and prompts."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from mcp_sql_analyst.config import Settings
from mcp_sql_analyst.server import create_server


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _extract_json(call_result: Any) -> Any:
    """Extract JSON payload from FastMCP `call_tool` return values."""
    content_blocks = call_result[0] if isinstance(call_result, tuple) else call_result
    text = content_blocks[0].text
    return json.loads(text)


def test_server_exposes_all_tools_resources_and_prompts(test_settings: Settings) -> None:
    server = create_server(settings=test_settings)

    tools = _run(server.list_tools())
    tool_names = {tool.name for tool in tools}
    assert tool_names == {
        "list_tables",
        "describe_table",
        "sample_rows",
        "run_readonly_query",
        "explain_query",
    }

    resources = _run(server.list_resources())
    resource_uris = {str(res.uri) for res in resources}
    assert "schema://overview" in resource_uris

    templates = _run(server.list_resource_templates())
    template_uris = {tpl.uriTemplate for tpl in templates}
    assert "schema://table/{table_name}" in template_uris

    prompts = _run(server.list_prompts())
    prompt_names = {prompt.name for prompt in prompts}
    assert prompt_names == {"revenue_analysis", "data_quality_audit"}


def test_mcp_tool_workflow(test_settings: Settings) -> None:
    server = create_server(settings=test_settings)

    # list_tables
    tables_res = _run(server.call_tool("list_tables", {}))
    tables = _extract_json(tables_res)
    # FastMCP may wrap list results as separate content blocks or a JSON array
    if isinstance(tables, dict) and "table_name" in tables:
        raw_blocks = tables_res[0] if isinstance(tables_res, tuple) else tables_res
        tables = [json.loads(block.text) for block in raw_blocks]
    table_names = [t["table_name"] for t in tables]
    assert "customers" in table_names
    assert "invoices" in table_names

    # describe_table
    desc_res = _run(server.call_tool("describe_table", {"table_name": "customers"}))
    desc = _extract_json(desc_res)
    assert desc["table_name"] == "customers"
    assert desc["primary_keys"] == ["customer_id"]

    # sample_rows
    sample_res = _run(server.call_tool("sample_rows", {"table_name": "customers", "limit": 3}))
    sample = _extract_json(sample_res)
    assert sample["row_count"] == 3

    # run_readonly_query
    query_res = _run(
        server.call_tool(
            "run_readonly_query",
            {"sql": "SELECT status, COUNT(*) AS cnt FROM subscriptions GROUP BY status"},
        )
    )
    payload = _extract_json(query_res)
    assert payload["columns"] == ["status", "cnt"]
    assert payload["row_count"] >= 1
    assert "normalized_sql" in payload
    assert "execution_ms" in payload

    # explain_query
    explain_res = _run(
        server.call_tool(
            "explain_query",
            {"sql": "SELECT * FROM invoices WHERE customer_id = 1"},
        )
    )
    plan_payload = _extract_json(explain_res)
    assert len(plan_payload["plan"]) >= 1


def test_mcp_resources_and_prompts(test_settings: Settings) -> None:
    server = create_server(settings=test_settings)

    overview_contents = _run(server.read_resource("schema://overview"))
    overview_text = overview_contents[0].content
    assert "Database Schema Overview" in overview_text
    assert "subscriptions" in overview_text

    table_contents = _run(server.read_resource("schema://table/invoices"))
    table_text = table_contents[0].content
    assert "`invoices`" in table_text
    assert "Foreign Keys" in table_text

    rev_prompt = _run(server.get_prompt("revenue_analysis", {"timeframe": "Q4 2026"}))
    rev_text = rev_prompt.messages[0].content.text
    assert "Q4 2026" in rev_text
    assert "MRR" in rev_text

    dq_prompt = _run(server.get_prompt("data_quality_audit", {"table_name": "customers"}))
    dq_text = dq_prompt.messages[0].content.text
    assert "`customers`" in dq_text
    assert "NULL" in dq_text
