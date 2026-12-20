"""The board serves fleet_recap's answer with the beads store, read-only, to a reader it allows
(owner, 2026-12-20)."""

from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient
from test_confirm import ANTHROPIC, bridge, reached  # noqa: F401

from claude_voice import board

RECAP = {"sessions": [{"id": "s1", "name": "Chief*", "app_url": "https://claude.ai/code/x"}], "beads": {"open": []}}


class Routes:
    """Stands in for the MCP server: keeps the routes it is given, as custom_route does."""

    def __init__(self):
        self.routes = []

    def custom_route(self, path, methods):
        def add(fn):
            self.routes.append(Route(path, fn, methods=methods))
            return fn

        return add


def client(allowed):
    mcp = Routes()
    asked = []

    def recap():
        asked.append(True)
        return RECAP

    board.route(mcp, recap, allowed)
    return TestClient(Starlette(routes=mcp.routes)), asked


def test_the_board_answers_only_a_reader_it_allows():
    yes, _ = client(lambda request: True)
    assert yes.get(board.PATH).json() == RECAP
    no, asked = client(lambda request: False)
    response = no.get(board.PATH)
    assert response.status_code == 403 and response.json() == board.REFUSED and asked == []


def test_the_board_answers_only_a_read():
    c, asked = client(lambda request: True)
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        assert c.request(method, board.PATH).status_code == 405
    assert asked == []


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
        response = await c.get(board.PATH, headers={"X-Forwarded-For": "10.0.0.7"})
    assert response.status_code == 200
    body = response.json()
    assert [s["name"] for s in body["sessions"]] == ["desk"]
    assert "beads" in body  # here only its error, since no beads store is set


async def test_the_bridge_refuses_the_board_from_outside_the_vpn(bridge):  # noqa: F811
    async with reached(bridge["server"], peer=VPN_PROXY) as c:
        forwarded = await c.get(board.PATH, headers={"X-Forwarded-For": ANTHROPIC})
        written = await c.post(board.PATH, headers={"X-Forwarded-For": "10.0.0.7"})
    async with reached(bridge["server"], peer=ANTHROPIC) as c:
        direct = await c.get(board.PATH)
    assert forwarded.status_code == direct.status_code == 403
    assert written.status_code == 405
