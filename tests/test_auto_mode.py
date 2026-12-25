"""A refusal from Claude Code's auto mode that the owner's passkey didn't clear (ledger F615, F56).

Auto mode weighs what the owner types in the session. A passkey confirmation usually clears its
refusal, and when it doesn't, another link can't either: the session is told to have the owner type.
"""

import json
import time
from datetime import UTC, datetime

import pytest
from test_confirm import (
    bridge,  # noqa: F401 - the fixture
    call,
    outcome,
    owner_confirms,
    owner_registers,
    path_of,
    reached,
    transcript,
)

from claude_voice import auto_mode, confirm
from claude_voice.store import Store

CHECKED = 1_800_000_000.0
REFUSAL = "Permission for this action was denied by the Claude Code auto mode classifier. Reason: [Destructive]."


def stamp(at):
    return datetime.fromtimestamp(at, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def made(tool, at, answer="ok", kind=None, **more):
    """A call of `tool` and its result, as Claude Code writes both; `kind` is its toolDenialKind."""
    use = f"toolu_{tool}_{at}"
    block = {"type": "tool_result", "tool_use_id": use, "content": answer, "is_error": kind is not None}
    return [
        {
            "type": "assistant",
            "timestamp": stamp(at),
            "message": {"content": [{"type": "tool_use", "id": use, "name": tool}]},
        },
        {
            "type": "user",
            "timestamp": stamp(at + 1),
            "message": {"content": [block]},
            **({"toolDenialKind": kind} if kind else {}),
            **more,
        },
    ]


def refused(tool, at):
    return made(tool, at, REFUSAL, "automode-blocked")


def typed(at, kind="human"):
    return [
        {"type": "user", "timestamp": stamp(at), "origin": {"kind": kind}, "message": {"content": "Yes, delete it"}}
    ]


def written(tmp_path, *steps):
    path = tmp_path / "t.jsonl"
    path.write_text("".join(json.dumps(x) + "\n" for step in steps for x in step), encoding="utf-8", newline="")
    return path


def test_a_refusal_after_the_owner_s_yes_is_seen_in_the_transcript(tmp_path):
    before = refused("Bash", CHECKED - 100)
    assert auto_mode.refused_since(written(tmp_path, before), CHECKED) is None
    assert auto_mode.refused_since(written(tmp_path, before, refused("Bash", CHECKED + 5)), CHECKED) == "Bash"
    # A look at what the refusal left, which auto mode lets through, changes nothing.
    looked = [refused("Bash", CHECKED + 5), made("Bash", CHECKED + 9)]
    assert auto_mode.refused_since(written(tmp_path, *looked), CHECKED) == "Bash"
    assert auto_mode.refused_since(tmp_path / "none.jsonl", CHECKED) is None


def test_only_the_first_call_of_a_tool_since_the_yes_tells_whether_auto_mode_took_it(tmp_path):
    # The confirmed action went through, and another one was refused: a link can clear that one.
    path = written(tmp_path, made("Bash", CHECKED + 5), refused("Bash", CHECKED + 60))
    assert auto_mode.refused_since(path, CHECKED) is None
    # Nor a refusal from anything but auto mode.
    path = written(tmp_path, made("Bash", CHECKED + 5, "Not run.", "permission-rule"))
    assert auto_mode.refused_since(path, CHECKED) is None


@pytest.mark.parametrize(("kind", "tool"), [("human", None), ("peer", "Bash")])
def test_what_the_owner_types_in_the_session_ends_a_refusal_their_passkey_didn_t_clear(tmp_path, kind, tool):
    path = written(tmp_path, refused("Bash", CHECKED + 5), typed(CHECKED + 60, kind))
    assert auto_mode.refused_since(path, CHECKED) == tool


def test_a_line_that_is_no_call_is_passed_over(tmp_path):
    path = written(tmp_path, refused("Bash", CHECKED + 5))
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write('{"half": \n[]\n{"type": "user", "message": null}\n{"type": "user", "timestamp": "soon"}\n')
    assert auto_mode.refused_since(path, CHECKED) == "Bash"


def test_a_confirmed_result_says_what_works_when_auto_mode_refuses_all_the_same(tmp_path):
    book = confirm.Confirmations(Store(tmp_path / "b.db"))
    asked = book.ask("sid-1", "desk", "Delete the old prototype")
    book.decide(asked["link"], confirmed=True)
    means = book.check(asked["code"], "sid-1")["means"]
    assert "auto mode refuses" in means and "type their OK in this session" in means and "confirm_ask again" in means
    # A call refused with a blocked_call is let through by the bridge, whatever auto mode says.
    asked = book.ask("sid-1", "desk", "Delete it", {"tool": "Bash", "call": "rm x", "cwd": "/a", "key": "k"})
    book.decide(asked["link"], confirmed=True)
    assert "auto mode" not in book.check(asked["code"], "sid-1")["means"]


async def test_a_session_auto_mode_refused_after_a_passkey_yes_is_told_the_owner_must_type(bridge):  # noqa: F811
    async with reached(bridge["server"]) as app:
        key = await owner_registers(app, bridge["store"])
        transcript(bridge["projects"], bridge["cwd"], "sid-7", "toolu_desk")
        ask = {"summary": "Delete the old prototype"}
        first = outcome(await call(app, "confirm_ask", ask, tool_use_id="toolu_desk"))
        await owner_confirms(app, path_of(first["link"]), key)
        assert outcome(await call(app, "confirm_check", {"code": first["code"]}, tool_use_id="toolu_desk"))[
            "status"
        ] == ("confirmed")
        # A yes that hasn't been refused leaves the next request its link.
        assert "link" in outcome(await call(app, "confirm_ask", {"summary": "Push it"}, tool_use_id="toolu_desk"))

        path = next(p for p in bridge["projects"].rglob("*.jsonl") if "toolu_desk" in p.read_text(encoding="utf-8"))
        with path.open("a", encoding="utf-8", newline="") as f:
            f.writelines(json.dumps(x) + "\n" for x in refused("Bash", time.time() + 1))
        again = outcome(await call(app, "confirm_ask", ask, tool_use_id="toolu_desk"))
        assert again["status"] == "type_ok" and "link" not in again and first["code"] in again["next_step"]
        assert "type" in again["tell_the_relay"] and "Delete the old prototype" in again["tell_the_relay"]
        assert '"desk"' in again["tell_the_relay"] and "/confirm/r/" not in again["tell_the_relay"]
        # Asked once more, it is another action, as the session was told to say so.
        assert "link" in outcome(await call(app, "confirm_ask", ask, tool_use_id="toolu_desk"))
