"""The board serves fleet_recap's answer with the beads store, read-only and without a key, to the
owner's devices on their VPN (owner, 2026-12-20, ADR-CV-114)."""

import asyncio
import threading

import httpx
from starlette.applications import Starlette
from starlette.routing import Route
from test_confirm import ANTHROPIC, bridge, reached  # noqa: F401

from claude_voice import board

RECAP = {"sessions": [{"id": "s1", "name": "Chief*", "app_url": "https://claude.ai/code/x"}], "beads": {"open": []}}
HOSTS = ["pc.example.com", "127.0.0.1:*", "localhost:*", "[::1]:*"]
VPN_DEVICE = "10.0.0.7"


class Routes:
    """Stands in for the MCP server: keeps the routes it is given, as custom_route does."""

    def __init__(self):
        self.routes = []

    def custom_route(self, path, methods):
        def add(fn):
            self.routes.append(Route(path, fn, methods=methods))
            return fn

        return add


class Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


def served(peer=VPN_DEVICE, host="pc.example.com", clock=None):
    """The board on its own, reached from `peer` under the name `host`, with the reads it made."""
    mcp = Routes()
    asked = []

    def recap():
        asked.append(True)
        return RECAP

    board.route(mcp, recap, HOSTS, clock=clock or Clock())
    transport = httpx.ASGITransport(app=Starlette(routes=mcp.routes), client=(peer, 4321))
    return httpx.AsyncClient(transport=transport, base_url=f"http://{host}"), asked


async def test_the_board_answers_only_a_read():
    c, asked = served()
    async with c:
        for method in ("POST", "PUT", "DELETE", "PATCH", "HEAD"):
            assert (await c.request(method, board.PATH)).status_code == 405
    assert asked == []


async def test_the_board_answers_only_for_the_bridge_s_own_host_names():
    # A page whose name is pointed at the bridge's address (DNS rebinding) reads it as its own site,
    # from the browser's own private address: the name it uses is what tells it apart.
    for host, expected in (
        ("pc.example.com", 200),
        ("127.0.0.1:8811", 200),
        ("[::1]:8811", 200),
        ("localhost:8811", 200),
        ("evil.example:8811", 403),
        ("localhost.evil.example", 403),
    ):
        c, _ = served(host=host)
        async with c:
            assert (await c.get(board.PATH)).status_code == expected
    assert board.host_allowed("127.0.0.1", HOSTS) and not board.host_allowed("127.0.0.10:80", HOSTS)
    assert not board.host_allowed("", HOSTS) and not board.host_allowed("pc.example.com:8811", HOSTS)


async def test_the_board_is_read_once_for_readers_who_come_together():
    # bd reads one at a time, behind the sessions' own commands: readers who come together, or within
    # a few seconds, share one read.
    clock = Clock()
    c, asked = served(clock=clock)
    async with c:
        answers = await asyncio.gather(*(c.get(board.PATH) for _ in range(8)))
        clock.now += board.FRESH_SECONDS - 1
        await c.get(board.PATH)
        assert len(asked) == 1 and all(a.json() == RECAP for a in answers)
        clock.now += 2
        await c.get(board.PATH)
    assert len(asked) == 2


def failing_served(clock=None):
    mcp = Routes()
    asked = []

    def recap():
        asked.append(True)
        raise RuntimeError("the transcripts folder vanished")

    board.route(mcp, recap, HOSTS, clock=clock or Clock())
    transport = httpx.ASGITransport(app=Starlette(routes=mcp.routes), client=(VPN_DEVICE, 4321))
    return httpx.AsyncClient(transport=transport, base_url="http://pc.example.com"), asked


async def test_a_board_that_could_not_be_read_is_said_once_for_readers_who_come_together():
    # A failure is an answer too: readers who come together don't each run the read again.
    c, asked = failing_served()
    async with c:
        answers = await asyncio.gather(*(c.get(board.PATH) for _ in range(5)))
    assert len(asked) == 1
    assert all(a.status_code == 503 and "vanished" not in a.text for a in answers)


async def test_a_reader_who_leaves_mid_read_starts_no_second_read():
    started, release = threading.Event(), threading.Event()
    mcp, asked = Routes(), []

    def recap():
        asked.append(True)
        started.set()
        release.wait(5)
        return RECAP

    board.route(mcp, recap, HOSTS, clock=Clock())
    transport = httpx.ASGITransport(app=Starlette(routes=mcp.routes), client=(VPN_DEVICE, 4321))
    async with httpx.AsyncClient(transport=transport, base_url="http://pc.example.com") as c:
        first = asyncio.ensure_future(c.get(board.PATH))
        await asyncio.to_thread(started.wait, 5)
        first.cancel()
        second = asyncio.ensure_future(c.get(board.PATH))
        await asyncio.sleep(0.05)
        release.set()
        assert (await second).json() == RECAP
    assert len(asked) == 1


async def test_the_board_s_answer_is_never_kept_by_a_browser():
    c, _ = served()
    async with c:
        assert (await c.get(board.PATH)).headers["cache-control"] == "no-store"


def scope(peer, forwarded=None):
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return {"type": "http", "client": (peer, 40_000), "headers": headers}


def test_the_board_answers_only_a_reader_on_a_private_network():
    # Nginx on the server forwards from its VPN address and writes the real caller in X-Forwarded-For:
    # a device on the VPN passes, Anthropic's range does not, even though Nginx should already stop it.
    assert board.private_reader(scope("10.0.0.1", "10.0.0.7"))
    assert board.private_reader(scope("10.0.0.1"))
    assert not board.private_reader(scope("10.0.0.1", "160.79.104.10"))
    assert not board.private_reader(scope("10.0.0.1", "10.0.0.7, 160.79.104.10"))
    assert not board.private_reader(scope("1.1.1.1"))
    assert not board.private_reader(scope("10.0.0.1", "not an address"))


# -- through the bridge, as the Dashboard reaches it -------------------------------------

VPN_PROXY = "10.0.0.1"  # the server's VPN address, which Nginx forwards from


async def test_the_bridge_serves_the_board_with_the_beads_store(bridge):  # noqa: F811
    async with reached(bridge["server"], peer=VPN_PROXY) as c:
        response = await c.get(board.PATH, headers={"X-Forwarded-For": VPN_DEVICE})
    assert response.status_code == 200
    body = response.json()
    assert [s["name"] for s in body["sessions"]] == ["desk"]
    assert "beads" in body  # here only its error, since no beads store is set


async def test_the_bridge_refuses_the_board_from_outside_the_vpn(bridge):  # noqa: F811
    async with reached(bridge["server"], peer=VPN_PROXY) as c:
        forwarded = await c.get(board.PATH, headers={"X-Forwarded-For": ANTHROPIC})
        renamed = await c.get(board.PATH, headers={"X-Forwarded-For": VPN_DEVICE, "Host": "evil.example:8811"})
        written = await c.post(board.PATH, headers={"X-Forwarded-For": VPN_DEVICE})
    async with reached(bridge["server"], peer=ANTHROPIC) as c:
        direct = await c.get(board.PATH)
    assert forwarded.status_code == renamed.status_code == direct.status_code == 403
    assert written.status_code == 405
