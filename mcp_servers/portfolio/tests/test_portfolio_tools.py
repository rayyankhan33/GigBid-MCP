"""Portfolio MCP server through an in-memory MCP client (A1, A7): tools, resource templates, prompts."""

from __future__ import annotations

import pytest
from mcp.shared.memory import create_connected_server_and_client_session as connect

from mcp_servers.portfolio import server

pytestmark = pytest.mark.asyncio


async def test_every_tool_is_read_only_with_output_schema():
    async with connect(server.mcp._mcp_server) as s:
        tools = {t.name: t for t in (await s.list_tools()).tools}
    assert {"search_evidence", "get_case_study", "list_skills"} <= set(tools)
    for t in tools.values():
        assert t.outputSchema, t.name
        assert t.annotations.readOnlyHint is True and t.annotations.destructiveHint is False, t.name
    props = tools["search_evidence"].inputSchema["properties"]
    assert {"requirement", "k"} <= set(props)


async def test_resource_templates_and_prompts_are_listed():
    async with connect(server.mcp._mcp_server) as s:
        templates = {t.uriTemplate for t in (await s.list_resource_templates()).resourceTemplates}
        prompts = {p.name for p in (await s.list_prompts()).prompts}
    assert {"portfolio://case/{project_id}", "portfolio://proposal/{proposal_id}"} <= templates
    assert "answer_screening_question" in prompts


async def test_list_skills_and_case_study_roundtrip():
    async with connect(server.mcp._mcp_server) as s:
        skills = (await s.call_tool("list_skills", {})).structuredContent
        assert skills["persona"] == "ml_engineer" and skills["skills"]
        project = next(iter(skills["skills"].values()))[0]
        case = (await s.call_tool("get_case_study", {"project_id": project})).structuredContent
        res = await s.read_resource(f"portfolio://case/{project}")
    assert case["project_id"] == project and case["text"]
    assert case["text"][:80] in res.contents[0].text


async def test_search_evidence_returns_typed_items_and_hides_proposals_by_default():
    async with connect(server.mcp._mcp_server) as s:
        r = await s.call_tool("search_evidence", {"requirement": "AWS SageMaker deployment", "k": 5})
        props = await s.call_tool("search_evidence", {"requirement": "AWS SageMaker deployment", "k": 3, "outcome": "won"})
    assert not r.isError
    items = r.structuredContent["items"]
    assert 0 < len(items) <= 5
    for it in items:
        assert {"evidence_id", "type", "source", "date", "outcome", "score"} <= set(it)
        assert it["type"] != "proposal"
    assert all(it["type"] == "proposal" and it["outcome"] == "won" for it in props.structuredContent["items"])


async def test_unknown_case_study_is_an_error_and_bad_args_rejected():
    async with connect(server.mcp._mcp_server) as s:
        missing = await s.call_tool("get_case_study", {"project_id": "does-not-exist"})
        bad = await s.call_tool("search_evidence", {"requirement": "x", "k": 99})
    assert missing.isError and bad.isError
