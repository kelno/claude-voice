"""Carrying on a Claude app conversation whose MCP session the bridge no longer has (a fork feature: UPSTREAM.md).

The app opens an MCP session per conversation and sends its id with every call. The bridge forgets a
session when it restarts, and the MCP library ends one left idle for half an hour; the next call was
then answered "Session not found", as the protocol says, and the app opened a new session before it
sent the call again: three round trips, 2 to 5 s in the logs of December 2026, on top of the call.

Nothing the bridge needs is lost with the session: the caller signs in with each request, and the
conversation is known by the id itself. So a call naming a session the bridge doesn't have opens it
again under that id, as if its opening handshake had just been done, and is answered in it like any
other: it runs on when the connection drops, and can be cancelled.

It departs from the protocol on purpose, since an id the bridge never gave is taken too. A session its
client ended keeps its "not found", and so does one that a caller with another sign-in names, both for as
long as the bridge runs, which is as long as what it keeps under the id.
"""

from __future__ import annotations

import logging
from typing import Any

import anyio
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser, authorization_context
from mcp.server.connection import Connection
from mcp.server.runner import serve_connection
from mcp.server.streamable_http import SESSION_ID_PATTERN, StreamableHTTPServerTransport
from mcp.shared.jsonrpc_dispatcher import JSONRPCDispatcher
from starlette.requests import Request

log = logging.getLogger("claude_voice")

SESSION_HEADER = "mcp-session-id"
VERSION_HEADER = "mcp-protocol-version"
REMEMBERED = 10_000  # how many sessions are remembered as ended or by who opened them, the newest kept


def answer_forgotten(manager: Any) -> None:
    """Have the MCP library's session manager open a session again for a call that names one it
    doesn't have."""
    known, discard = manager._handle_stateful_request, manager._discard_session
    ended: dict[str, Any] = {}
    owners: dict[str, Any] = {}

    def remember(what: dict[str, Any], session: str, value: Any) -> None:
        what[session] = value
        while len(what) > REMEMBERED:
            del what[next(iter(what))]

    async def handle(scope: Any, receive: Any, send: Any) -> None:
        request = Request(scope)
        session = request.headers.get(SESSION_HEADER)
        if session in manager._session_owners and session not in owners:
            remember(owners, str(session), manager._session_owners[session])
        # RULE: a session its client ended stays not found
        ending = request.method == "DELETE" and session in manager._server_instances
        # RULE: an id the library takes for no session is left to it
        if session and not SESSION_ID_PATTERN.fullmatch(session):
            return await known(scope, receive, send)
        # Only for a call: a stream to listen on, or a session's end, is nothing without its session.
        # RULE: a call from a conversation whose session was forgotten is answered at once
        if session and request.method == "POST" and session not in ended:
            async with manager._session_creation_lock:  # two calls at once open it once
                caller = _signed_in(request)
                # RULE: a forgotten session is opened again only for the sign-in that had it
                if session not in manager._server_instances and owners.get(session, caller) == caller:
                    await _open_again(manager, session, caller, request)
                    remember(owners, session, caller)
        await known(scope, receive, send)
        if ending and session not in manager._server_instances:  # not when another sign-in asked
            remember(ended, str(session), True)

    async def discard_its_own(session: str, transport: Any) -> None:
        """The library's own, which takes whatever is under the id for the session that ended: no id
        came back there."""
        # RULE: a session that ends late leaves the one opened again under its id
        if manager._server_instances.get(session, transport) is transport:
            await discard(session, transport)
        elif not transport.is_terminated:
            with anyio.CancelScope(shield=True):
                await transport.terminate()

    manager._handle_stateful_request = handle
    manager._discard_session = discard_its_own


def _signed_in(request: Request) -> Any:
    """The sign-in a request came with, as the library keeps it for the session it opens."""
    user = request.scope.get("user")
    return authorization_context(user) if isinstance(user, AuthenticatedUser) else None


async def _open_again(manager: Any, session: str, caller: Any, request: Request) -> None:
    """Register `session` for this caller and start its loop, as the library does for a new one, but
    past the opening handshake, which the client did with the session now forgotten."""
    if manager.max_sessions is not None and len(manager._server_instances) >= manager.max_sessions:
        return  # the library answers it as not found, and refuses the new session the client asks for
    transport = StreamableHTTPServerTransport(
        mcp_session_id=session,
        is_json_response_enabled=manager.json_response,
        event_store=manager.event_store,
        security_settings=manager.security_settings,
        retry_interval=manager.retry_interval,
        idle_timeout=manager.session_idle_timeout,
    )
    if caller is not None:
        manager._session_owners[session] = caller
    manager._server_instances[session] = transport

    async def run(*, task_status: Any = anyio.TASK_STATUS_IGNORED) -> None:
        try:
            async with transport.connect() as (read, write):
                dispatcher: Any = JSONRPCDispatcher(read, write, inline_methods=frozenset({"initialize"}))
                connection = Connection.for_loop(
                    dispatcher, session_id=session, protocol_version_hint=request.headers.get(VERSION_HEADER)
                )
                connection.initialized.set()
                task_status.started()
                with transport.idle_scope or anyio.CancelScope():
                    await serve_connection(
                        manager.app, dispatcher, connection=connection, lifespan_state=manager._lifespan_state
                    )
        except Exception:
            log.exception("the MCP session opened again as %s broke off", session[:64])
        finally:
            await manager._discard_session(session, transport)

    await manager._task_group.start(run)
    log.info("opened MCP session %s again for a call that named it", session[:64])
