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
import logging
import time
from typing import TYPE_CHECKING, Any

from starlette.responses import JSONResponse

if TYPE_CHECKING:
    from collections.abc import Callable

    from starlette.requests import Request
    from starlette.types import Scope

log = logging.getLogger("claude_voice")

PATH = "/board"
REFUSED = {"error": "not allowed to read the board"}
UNREADABLE = {"error": "The board could not be read. The bridge's log says why."}
# How long one read's answer serves every reader. Each read holds the beads store about 0.8 s, which
# the sessions' own bd commands wait behind: at most one read in 15 s keeps that near 5% of the time,
# however many devices poll, and the board is never more than 15 s behind.
FRESH_SECONDS = 15.0


def route(
    mcp: Any, recap: Callable[[], dict[str, Any]], hosts: list[str], clock: Callable[[], float] = time.monotonic
) -> Callable[[Request], Any]:
    """Serve the board at PATH, GET only: `recap` is fleet_recap with the beads store, read by a
    reader on a private network that names the bridge by one of `hosts` (host_allowed)."""
    # One read in flight, its answer kept FRESH_SECONDS. The read is a task of its own that readers
    # wait on, shielded, so a reader who leaves mid-read doesn't let the next one start a second.
    kept: dict[str, Any] = {"at": None, "answer": None, "reading": None}

    async def read() -> tuple[int, dict[str, Any]]:
        try:
            # bd and the transcripts take about a second: off the event loop, as the tools run.
            answered = (200, await asyncio.to_thread(recap))
        except Exception:
            # A failure is kept too, so readers who come together don't each run it again.
            log.exception("the board could not be read")
            answered = (503, UNREADABLE)
        kept.update(at=clock(), answer=answered, reading=None)
        return answered

    async def answer() -> tuple[int, dict[str, Any]]:
        # RULE: the board is read once for readers who come together
        if kept["at"] is not None and clock() - kept["at"] < FRESH_SECONDS:
            return kept["answer"]
        if kept["reading"] is None:
            kept["reading"] = asyncio.ensure_future(read())
        return await asyncio.shield(kept["reading"])

    async def board(request: Request) -> JSONResponse:
        # Starlette answers HEAD on a GET route too, which would run the whole read.
        # RULE: the board answers only a read
        if request.method != "GET":
            return JSONResponse({"error": "only GET reads the board"}, 405, headers={"Allow": "GET"})
        # RULE: the board answers only for the bridge's own host names
        if not (private_reader(request.scope) and host_allowed(request.headers.get("host", ""), hosts)):
            return JSONResponse(REFUSED, 403)
        status, body = await answer()
        # RULE: the board's answer is never kept by a browser
        return JSONResponse(body, status, headers={"Cache-Control": "no-store"})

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
