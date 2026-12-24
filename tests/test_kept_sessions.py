"""A Claude app conversation carries on when the bridge no longer has its MCP session."""

import asyncio
import contextlib
import json
import time

import anyio
import httpx
from test_news import Desk, bridge, world  # noqa: F401
from test_server import TOKEN

from claude_voice import kept_sessions
from claude_voice.store import Store

FORGOTTEN = "0123456789abcdef0123456789abcdef"  # from before the bridge's restart
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "mcp-protocol-version": "2025-06-18",
    "Authorization": f"Bearer {TOKEN}",
}


async def post(app, body, session=FORGOTTEN, **headers):
    sent = {**HEADERS, **({"mcp-session-id": session} if session else {}), **headers}
    return await app.post("/mcp", json={"jsonrpc": "2.0", **body}, headers=sent)


def send(message, number=2):
    arguments = {"session": "billing-ab", "message": message}
    return {"id": number, "method": "tools/call", "params": {"name": "message_active_session", "arguments": arguments}}


def said(response):
    line = next(line for line in response.text.splitlines() if line.startswith("data: {"))
    return json.loads(line.removeprefix("data: "))


def answered(response):
    return said(response)["result"]["structuredContent"]


@contextlib.asynccontextmanager
async def reached(tmp_path, world, slow=0.0, **options):  # noqa: F811
    """The bridge over HTTP as the app reaches it, with one session, whose conversation takes `slow`
    seconds to read before a send."""
    root, live = world
    desk = Desk(live, str(root / "billing"))

    def read(sid, cwd):
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop()
            return list(desk.transcript)
        time.sleep(slow)
        return list(desk.transcript)

    async with (
        bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), read=read, budget=5, **options) as url,
        httpx.AsyncClient(base_url=url, timeout=10) as app,
    ):
        yield app, desk


def arrived(desk, words):
    return sum(words in str(m.message["content"]) for m in desk.transcript)


async def test_a_call_from_a_conversation_whose_session_was_forgotten_is_answered_at_once(tmp_path, world):  # noqa: F811
    """After each restart of the bridge, and half an hour of silence, the app had to open a new
    session before its call was taken: three more round trips, up to 5 s."""
    async with reached(tmp_path, world) as (app, _desk):
        first, second = await asyncio.gather(post(app, send("Run the export.")), post(app, send("And then?", 3)))
        again = await post(app, send("And the import?", 4))
        stranger = await post(app, send("Let me in."), "f" * 32, Authorization="Bearer not-the-token")
        listening = await app.get("/mcp", headers={**HEADERS, "mcp-session-id": "e" * 32})
    assert [r.status_code for r in (first, second, again)] == [200, 200, 200]
    # The conversation is still known by its id: one handle, and the guide handed over once.
    assert sum("handle" in answered(r) for r in (first, second, again)) >= 1 and "handle" not in answered(again)
    assert "guide" not in answered(again) and again.headers["mcp-session-id"] == FORGOTTEN
    assert stranger.status_code == 401 and listening.status_code == 404


async def test_a_dropped_connection_does_not_lose_a_forgotten_session_s_message(tmp_path, world):  # noqa: F811
    """Answered on its own, outside any session, the call ended with the connection."""
    async with reached(tmp_path, world, slow=1.0) as (app, desk):
        with contextlib.suppress(httpx.TimeoutException):
            await app.post(
                "/mcp",
                json={"jsonrpc": "2.0", **send("Keep this one.")},
                headers={**HEADERS, "mcp-session-id": FORGOTTEN},
                timeout=0.4,
            )
        assert not arrived(desk, "Keep this one.")
        await asyncio.sleep(2)
        assert arrived(desk, "Keep this one.") == 1


async def test_a_cancel_reaches_a_call_of_a_forgotten_session(tmp_path, world):  # noqa: F811
    async with reached(tmp_path, world, slow=1.0) as (app, desk):
        sending = asyncio.ensure_future(post(app, send("Never mind.", 7)))
        await asyncio.sleep(0.4)
        cancel = {"method": "notifications/cancelled", "params": {"requestId": 7}}
        assert (await post(app, cancel)).status_code == 202
        out = await sending
        await asyncio.sleep(1.5)
        assert not arrived(desk, "Never mind.")
    assert "result" not in said(out)


async def test_a_session_its_client_ended_stays_not_found(tmp_path, world):  # noqa: F811
    async with reached(tmp_path, world) as (app, _desk):
        assert (await post(app, send("One."))).status_code == 200
        ended = await app.delete("/mcp", headers={**HEADERS, "mcp-session-id": FORGOTTEN})
        after = await post(app, send("Two."))
    assert ended.status_code == 200 and after.status_code == 404


async def test_a_forgotten_session_is_opened_again_only_for_the_sign_in_that_had_it(monkeypatch):
    """The bridge keeps what a conversation follows under its session's id, so another sign-in naming
    the id after it was forgotten would have got its handle and its news."""
    served = []

    class Manager:
        _server_instances = {}
        _session_owners = {}
        _session_creation_lock = anyio.Lock()
        _discard_session = None

        async def _handle_stateful_request(self, scope, receive, send):
            served.append(scope["session"] in self._server_instances)

    manager = Manager()

    async def open_again(manager, session, caller, request):
        manager._server_instances[session] = object()
        manager._session_owners[session] = caller

    monkeypatch.setattr(kept_sessions, "_open_again", open_again)
    monkeypatch.setattr(kept_sessions, "_signed_in", lambda request: request.scope["who"])
    kept_sessions.answer_forgotten(manager)

    async def call(who, session):
        headers = [(b"mcp-session-id", session.encode())]
        await manager._handle_stateful_request(
            {"type": "http", "method": "POST", "headers": headers, "who": who, "session": session}, None, None
        )

    def forget():
        manager._server_instances.clear()
        manager._session_owners.clear()

    await call("A", "opened-again")
    forget()
    await call("B", "opened-again")
    await call("A", "opened-again")
    assert served == [True, False, True]
    manager._server_instances["opened"] = object()  # by the library, with its own handshake
    manager._session_owners["opened"] = "A"
    await call("A", "opened")
    forget()
    served.clear()
    await call("B", "opened")
    assert served == [False]


async def test_an_id_the_library_takes_for_no_session_is_left_to_it(tmp_path, world):  # noqa: F811
    """Opened, it raised in the library: a 500 and a traceback in the log."""
    async with reached(tmp_path, world) as (app, _desk):
        assert (await post(app, send("One."), "a b")).status_code == 404


async def test_a_session_that_ends_late_leaves_the_one_opened_again_under_its_id():
    """The library forgets an ended session by its id, once its last answer is sent. By then a call may
    have opened the id again, and that session ran on where no cancel reached it."""

    class Transport:
        is_terminated = False

        async def terminate(self):
            self.is_terminated = True

    class Manager:
        def __init__(self):
            self._server_instances, self._session_owners = {}, {}

        async def _handle_stateful_request(self, scope, receive, send): ...

        async def _discard_session(self, session, transport):
            self._server_instances.pop(session, None)
            self._session_owners.pop(session, None)
            await transport.terminate()

    manager, old, new = Manager(), Transport(), Transport()
    kept_sessions.answer_forgotten(manager)
    manager._server_instances["id"], manager._session_owners["id"] = new, "A"
    await manager._discard_session("id", old)
    assert manager._server_instances == {"id": new} and manager._session_owners == {"id": "A"}
    assert old.is_terminated and not new.is_terminated
    await manager._discard_session("id", new)
    assert not manager._server_instances and not manager._session_owners and new.is_terminated


async def test_a_session_left_idle_is_opened_again_too(tmp_path, world, monkeypatch):  # noqa: F811
    opened = []
    answer = kept_sessions.answer_forgotten

    def with_a_short_idle(manager):
        manager.session_idle_timeout = 0.3
        answer(manager)
        opened.append(manager)

    monkeypatch.setattr(kept_sessions, "answer_forgotten", with_a_short_idle)
    hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "app", "version": "1"}}
    async with reached(tmp_path, world) as (app, _desk):
        first = await post(app, {"id": 1, "method": "initialize", "params": hello}, None)
        session = first.headers["mcp-session-id"]
        await post(app, {"method": "notifications/initialized"}, session)
        assert (await post(app, send("One."), session)).status_code == 200
        await asyncio.sleep(1)
        assert session not in opened[0]._server_instances
        assert (await post(app, send("Two.", 3), session)).status_code == 200
