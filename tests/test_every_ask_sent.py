"""The fork sends every ask (UPSTREAM.md, "The same ask sent twice"), with its note under it.

Fork copies of upstream's tests in test_ask_in_budget.py, which compare the whole text sent and are
skipped here (tests/not_here.py, SENT_TEXT): these compare each message's first line, the ask.
"""

from __future__ import annotations

from mcp.client import Client
from test_ask import Target, call
from test_ask_in_budget import a_session_that_never_answers, bridge, live, root  # noqa: F401 - fixtures


def asks(sent: list[str]) -> list[str]:
    return [text.splitlines()[0] for text in sent]


async def test_every_ask_to_a_session_still_working_is_sent_the_same_one_too(tmp_path, root, live):  # noqa: F811
    sent: list[str] = []
    target, deliver = a_session_that_never_answers(live, root, sent, delivery_seconds=0)
    async with Client(bridge(tmp_path, root, live, target, deliver, budget=0.3)) as c:
        for message in ("Is it done?", "And the tests?", "Is it done?"):
            await call(c, "ask_active_session", session="billing-ab", message=message, wait_seconds=60)
    assert asks(sent) == ["Is it done?", "And the tests?", "Is it done?"]


async def test_an_ask_that_could_not_be_delivered_is_sent_again_when_asked_again(tmp_path, root, live):  # noqa: F811
    target = Target(live, str(root / "billing"))
    sent: list[str] = []

    async def deliver(name, text):
        sent.append(text)
        return {"delivered": False, "detail": "socket gone"}

    async with Client(bridge(tmp_path, root, live, target, deliver, budget=0.3)) as c:
        for _ in range(2):
            args = {"session": "billing-ab", "message": "go", "wait_seconds": 1}
            assert (await c.call_tool("ask_active_session", args)).is_error
    assert asks(sent) == ["go", "go"]
