"""The fork switches start_role off (UPSTREAM.md): then no door starts a role, the event API's included."""

from __future__ import annotations

import httpx
from test_roles import SECRET, Starter, bridge, ready_clone, world  # noqa: F401 - world is a fixture

from claude_voice.oauth import OAuthProvider
from claude_voice.server import SWITCHED_OFF, build_app


async def test_the_event_api_starts_no_role_while_start_role_is_switched_off(tmp_path, world):  # noqa: F811
    starter = Starter(world[2])
    ready_clone(world)

    def oauth(store):
        return OAuthProvider(store, SECRET, "http://127.0.0.1:8811", static_token=SECRET)

    app = build_app(bridge(tmp_path, world, starter, oauth=oauth, switched_off=SWITCHED_OFF))
    auth = {"Authorization": f"Bearer {SECRET}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8811") as c:
        started = await c.post("/api/v1/roles/contribute/start", json={"task": "Fix a typo"}, headers=auth)
    assert started.status_code == 404 and started.json() == {"error": "no roles here"}
    assert not starter.calls
