"""The board: what the Beads board artifact reads through fleet_recap, served over plain HTTP so a
page outside claude.ai, such as a note in the owner's vault, can show it (owner, 2026-12-20).

It only reads: it hands over fleet_recap's answer with the beads store, and has no way to write,
resume or send anything. It takes no key: the owner's devices on their VPN read it, and nothing else
(owner, 2026-12-20). The proxy in front of the bridge is what keeps everyone else out, as it does for
the sign-in and confirm pages; `private_reader` refuses them here too, should the proxy let one by.

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

import asyncio
import ipaddress
from typing import TYPE_CHECKING, Any

from starlette.responses import JSONResponse

if TYPE_CHECKING:
    from collections.abc import Callable

    from starlette.requests import Request
    from starlette.types import Scope

PATH = "/board"
REFUSED = {"error": "not allowed to read the board"}


def route(
    mcp: Any, recap: Callable[[], dict[str, Any]], allowed: Callable[[Request], bool]
) -> Callable[[Request], Any]:
    """Serve the board at PATH, GET only: `recap` is fleet_recap with the beads store, and `allowed`
    says whether a request may read it."""

    async def board(request: Request) -> JSONResponse:
        # RULE: the board answers only a reader it allows
        if not allowed(request):
            return JSONResponse(REFUSED, 403)
        # bd and the transcripts take about a second: off the event loop, as the tools run.
        return JSONResponse(await asyncio.to_thread(recap))

    # RULE: the board answers only a read
    mcp.custom_route(PATH, methods=["GET"])(board)
    return board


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
