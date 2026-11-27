"""Workspace MCP tools through an in-memory MCP client (A3, A7)."""

from __future__ import annotations

from datetime import datetime

import pytest
from mcp.shared.memory import create_connected_server_and_client_session as connect

from mcp_servers.workspace import server

pytestmark = pytest.mark.asyncio

MONDAY = "2026-11-30"  # a Monday


async def test_tools_have_annotations_and_output_schemas():
    async with connect(server.mcp._mcp_server) as s:
        tools = {t.name: t for t in (await s.list_tools()).tools}
    assert set(tools) == {"free_slots", "create_interview_hold", "create_email_draft"}
    for t in tools.values():
        assert t.outputSchema, t.name
        assert t.annotations is not None and t.annotations.destructiveHint is False
    assert tools["free_slots"].annotations.readOnlyHint is True
    assert tools["create_interview_hold"].annotations.readOnlyHint is False
    assert "idempotency_key" in tools["create_email_draft"].inputSchema["required"]


async def test_free_slots_are_in_working_hours_on_weekdays():
    async with connect(server.mcp._mcp_server) as s:
        r = await s.call_tool("free_slots", {"start_date": MONDAY, "days": 7, "duration_min": 30, "max_slots": 10})
    assert not r.isError
    slots = r.structuredContent["slots"]
    assert slots
    for sl in slots:
        st, en = datetime.fromisoformat(sl["start"]), datetime.fromisoformat(sl["end"])
        assert st.weekday() < 5
        assert 10 <= st.hour and (en.hour, en.minute) <= (18, 0)
        assert (en - st).total_seconds() == 30 * 60


async def test_hold_is_idempotent_and_blocks_the_slot():
    async with connect(server.mcp._mcp_server) as s:
        first = (await s.call_tool("free_slots", {"start_date": MONDAY, "days": 1, "max_slots": 1})).structuredContent["slots"][0]
        args = {"start": first["start"], "duration_min": 30, "title": "Interview: test client", "idempotency_key": "hold-key-0001"}
        h1 = (await s.call_tool("create_interview_hold", args)).structuredContent
        h2 = (await s.call_tool("create_interview_hold", args)).structuredContent
        after = (await s.call_tool("free_slots", {"start_date": MONDAY, "days": 1, "max_slots": 10})).structuredContent["slots"]
    assert h1["hold_id"] == h2["hold_id"] and h1["status"] == "tentative"
    assert first["start"] not in {x["start"] for x in after}


async def test_email_draft_never_sends_and_replays():
    args = {"to": "client@example.com", "subject": "Interview slots", "body": "Here are three times.", "idempotency_key": "mail-key-0001"}
    async with connect(server.mcp._mcp_server) as s:
        d1 = (await s.call_tool("create_email_draft", args)).structuredContent
        d2 = (await s.call_tool("create_email_draft", args)).structuredContent
    assert d1["status"] == "draft" and d1["draft_id"] == d2["draft_id"]


async def test_invalid_arguments_are_rejected():
    async with connect(server.mcp._mcp_server) as s:
        r1 = await s.call_tool("free_slots", {"days": 30})
        r2 = await s.call_tool("create_interview_hold", {"start": "2026-11-30T10:00:00+05:00", "duration_min": 5, "title": "x",
                                                         "idempotency_key": "short"})
    assert r1.isError and r2.isError
