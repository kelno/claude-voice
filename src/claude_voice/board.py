"""The board: what the Beads board artifact reads through fleet_recap, served over plain HTTP so a
page outside claude.ai, such as a note in the owner's vault, can show it (owner, 2026-12-20).

It only reads: it hands over fleet_recap's answer with the beads store, and has no way to write,
resume or send anything. It takes no key: the owner's devices on their VPN read it, and nothing else
(owner, 2026-12-20). The proxy in front of the bridge is what keeps everyone else out, as it does for
the sign-in and confirm pages; `private_reader` refuses them here too, should the proxy let one by.
With no key, two more things guard it. It answers only under the bridge's own names, as its MCP
endpoint does, so a page elsewhere can't read it by pointing its own name at the bridge's address
(DNS rebinding). And readers who come together share one read: bd reads one at a time, behind the
sessions' own commands, so many readers must not queue that many reads.

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

import asyncio
import ipaddress
import time
from typing import TYPE_CHECKING, Any

from starlette.responses import JSONResponse

if TYPE_CHECKING:
    from collections.abc import Callable

    from starlette.requests import Request
    from starlette.types import Scope

PATH = "/board"
REFUSED = {"error": "not allowed to read the board"}
# How long one read's answer serves every reader: a Dashboard on a few devices reads it no more
# often than this, and a page refreshing faster sees the same answer.
FRESH_SECONDS = 5.0


def route(
    mcp: Any, recap: Callable[[], dict[str, Any]], hosts: list[str], clock: Callable[[], float] = time.monotonic
) -> Callable[[Request], Any]:
    """Serve the board at PATH, GET only: `recap` is fleet_recap with the beads store, read by a
    reader on a private network that names the bridge by one of `hosts` (host_allowed)."""
    reading = asyncio.Lock()
    kept: dict[str, Any] = {"at": None, "answer": None}

    async def answer() -> dict[str, Any]:
        async with reading:
            # RULE: the board is read once for readers who come together
            if kept["at"] is None or clock() - kept["at"] >= FRESH_SECONDS:
                # bd and the transcripts take about a second: off the event loop, as the tools run.
                kept["answer"] = await asyncio.to_thread(recap)
                kept["at"] = clock()
            return kept["answer"]

    async def board(request: Request) -> JSONResponse:
        # Starlette answers HEAD on a GET route too, which would run the whole read.
        # RULE: the board answers only a read
        if request.method != "GET":
            return JSONResponse({"error": "only GET reads the board"}, 405, headers={"Allow": "GET"})
        # RULE: the board answers only for the bridge's own host names
        if not (private_reader(request.scope) and host_allowed(request.headers.get("host", ""), hosts)):
            return JSONResponse(REFUSED, 403)
        # RULE: the board's answer is never kept by a browser
        return JSONResponse(await answer(), headers={"Cache-Control": "no-store"})

    mcp.custom_route(PATH, methods=["GET"])(board)
    return board


def host_allowed(host: str, hosts: list[str]) -> bool:
    """Whether `host`, a request's Host header, is one of `hosts`, read as the MCP transport reads
    its allowed hosts: exactly, or "name:*" for that name on any port, or with none."""
    for allowed in hosts:
        if allowed.endswith(":*"):
            name = allowed[:-2]
            if host == name or host.startswith(f"{name}:"):
                return True
        elif host == allowed:
            return True
    return False


def _private(address: str) -> bool:
    try:
        return ipaddress.ip_address(address.strip()).is_private
    except ValueError:
        return False


def private_reader(scope: Scope) -> bool:
    """Whether a request comes from a private network, the owner's VPN among them: the address it
    connects from, and every one in X-Forwarded-For, which the proxy overwrites with the caller's own,
    so a caller the proxy forwards from the internet is refused though the proxy itself is private."""
    peer = str((scope.get("client") or ("", 0))[0])
    forwarded = [
        address
        for name, value in scope.get("headers") or []
        if name == b"x-forwarded-for"
        for address in value.decode("latin-1").split(",")
    ]
    # RULE: the board answers only a reader on a private network
    return all(_private(a) for a in [peer, *forwarded])
