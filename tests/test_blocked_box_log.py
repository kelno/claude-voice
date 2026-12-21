"""A call the fork answers at once is no box that reached the owner (blocked_calls.py, ADR-CV-115).

Upstream logs why each box came to the owner (boxes.py), for `claude-voice boxes` and the work page.
The fork's hook route refuses a background session's call before any box shows, so only a prompt
the fork leaves open is labelled and logged; a refused one counted as a box would be a false line.

The fork's own.
"""

from __future__ import annotations

import asyncio

import httpx
from starlette.applications import Starlette
from test_activity_api import Routes

from claude_voice import api
from claude_voice.store import Store

SECRET = "a-secret-for-the-blocked-box-tests"
HOST = "http://127.0.0.1:8811"
BEARER = {"Authorization": f"Bearer {SECRET}"}
APPROVAL = {"session_id": "s1", "kind": "approval", "tool": "Bash", "input": {"command": "make lint"}}


def bridge(tmp_path, answer):
    labelled: list[str] = []

    async def decide(prompt):
        return answer

    def triage(prompt_id, session, box):
        labelled.append(prompt_id)
        return "not in auto mode"

    async def check(token: str) -> bool:
        return token == SECRET

    events = api.EventApi(
        Store(tmp_path / "web.db"),
        SECRET,
        HOST,
        check,
        sessions=lambda: {},
        get_active=lambda: None,
        set_active=lambda a, b: {},
        output=lambda *a: {},
        pending=lambda s: {},
        prs=None,  # type: ignore[arg-type]
        news=lambda c: {},
        decide=decide,
        triage=triage,
    )
    routes = Routes()
    events.routes(routes)
    app = Starlette(routes=routes.routes)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=HOST), labelled


async def opened(client):
    out = await client.post("/api/v1/prompts", json=APPROVAL, headers=BEARER)
    await asyncio.sleep(0.2)  # room for a label that runs aside
    return out.json()


async def test_a_call_the_bridge_answers_at_once_is_never_logged_as_a_box(tmp_path):
    client, labelled = bridge(tmp_path, {"behavior": "deny", "message": "ask with confirm_ask"})
    async with client:
        out = await opened(client)
    assert out["answer"]["behavior"] == "deny" and labelled == []


async def test_a_box_the_bridge_leaves_open_is_logged_with_its_cause(tmp_path):
    client, labelled = bridge(tmp_path, None)
    async with client:
        out = await opened(client)
    assert labelled == [out["id"]]
