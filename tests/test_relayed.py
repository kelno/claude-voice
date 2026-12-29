"""What a session is told about a message the relay sends it: who sees what, and where to answer."""

import json
import os

import pytest
import test_news as news
from claude_agent_sdk import project_key_for_directory
from mcp.client import Client
from test_ask import Target, bridge, call
from test_news import world  # noqa: F401  # the fixture the harness below needs

from claude_voice.store import Store
from claude_voice.tool_texts import RELAYED_MESSAGE_NOTE, unplaced_note


@pytest.fixture
def root(tmp_path):
    (tmp_path / "src" / "billing").mkdir(parents=True)
    return tmp_path / "src"


@pytest.fixture
def live(tmp_path):
    d = tmp_path / "live"
    d.mkdir()
    return d


def test_the_note_says_who_sees_what_and_where_to_answer():
    note = RELAYED_MESSAGE_NOTE
    assert "relay" in note
    assert "owner" in note and "sees only" in note
    assert "self-contained" in note
    assert "can't receive a SendMessage" in note and "reply text" in note
    # Only a quote is approval, and the passkey for what a quote can't settle (owner, 2026-11-15).
    assert "Only the owner's quoted words are their approval" in note and "account or ideas" in note
    assert "confirm_ask" in note


def test_both_notes_are_one_text_but_for_the_sender_and_the_answer():
    from claude_voice.tool_texts import relayed_note

    by_session = relayed_note("planner, a Claude Code session", "Answer by SendMessage.")
    shared = RELAYED_MESSAGE_NOTE.split("passes on. ", 1)[0].split(" working", 1)[1]
    assert shared in by_session
    assert RELAYED_MESSAGE_NOTE.split("self-contained. ", 1)[1] == by_session.split("SendMessage. ", 1)[1]


async def test_a_relayed_message_carries_the_note_after_its_own_words(tmp_path, root, live):
    target = Target(live, str(root / "billing"))
    sent = []

    async def deliver(name, text):
        sent.append(text)
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        await call(c, "message_active_session", session="billing-ab", message="Is the export fixed?")
        await call(c, "ask_active_session", session="billing-ab", message="And the import?", wait_seconds=0)
    assert sent[0].startswith("Is the export fixed?") and RELAYED_MESSAGE_NOTE in sent[0]
    assert sent[1].startswith("And the import?") and RELAYED_MESSAGE_NOTE in sent[1]


async def from_a_claude_code_session(tmp_path, world, *calls):  # noqa: F811
    """What billing-ab got from each call, made by the Claude Code session "planner" on this PC
    (its call carries its tool-call id, which its transcript records) or, with meta None, by the
    claude.ai relay."""
    root, live = world
    desk = news.Desk(live, str(root / "billing"))
    planner = news.Desk(live, str(root / "billing"), name="planner", sid="sid-cc", pid=os.getppid())
    record = tmp_path / "projects" / project_key_for_directory(planner.cwd) / "sid-cc.jsonl"
    record.parent.mkdir(parents=True)
    record.write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "toolu_planner_1"}]}})
        + "\n",
        encoding="utf-8",
        newline="",
    )
    got = []
    async with news.bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), planner) as url:
        http, client = news.conversation(url)
        async with http, client as c:
            for tool, args, meta in calls:
                out = await c.call_tool(tool, {**args, "handle": news.HANDLE} if meta is None else args, meta=meta)
                assert not out.is_error, out.content
                got.append(desk.transcript[-1].message["content"])
    return got


PLANNER = {"claudecode/toolUseId": "toolu_planner_1"}


async def test_a_message_from_a_claude_code_session_says_to_answer_it_by_direct_message(tmp_path, world):  # noqa: F811
    # A Claude Code session has an inbox: a direct message wakes it, while a reply in the text is
    # seen only when it next reads the session (owner, 2026-11-14; ledger F38).
    by_planner, by_voice = await from_a_claude_code_session(
        tmp_path,
        world,
        ("message_active_session", {"session": "billing-ab", "message": "Go."}, PLANNER),
        ("message_active_session", {"session": "billing-ab", "message": "And you?"}, None),
    )
    assert by_planner.startswith("Go.\n\n[Sent through the claude-voice bridge by planner,")
    assert 'SendMessage to "planner"' in by_planner and "confirm_ask" in by_planner
    assert "inbox" not in by_planner and RELAYED_MESSAGE_NOTE not in by_planner
    # The claude.ai relay can't receive a SendMessage: its note is unchanged.
    assert by_voice == f"And you?\n\n{RELAYED_MESSAGE_NOTE}"


async def test_a_sender_renamed_on_the_bridge_alone_is_answered_at_claude_code_s_own_name(tmp_path, world):  # noqa: F811
    """A session in a terminal keeps Claude Code's own name after a rename, so a SendMessage to the
    bridge's name for it reached nobody."""
    Store(tmp_path / "bridge.db").rename("sid-cc", "planner", "Chief of plans", ["planner"])
    [sent] = await from_a_claude_code_session(
        tmp_path, world, ("message_active_session", {"session": "billing-ab", "message": "Go."}, PLANNER)
    )
    assert 'SendMessage to "planner"' in sent and "Chief of plans" not in sent


def test_a_sender_being_renamed_is_named_both_ways():
    """Renamed in the middle of its turn, a background session has its new name in Claude Code once that
    turn ends, which is most often before the answer comes."""
    from claude_voice.tool_texts import session_note

    note = session_note("planner", False, "Chief of plans")
    assert 'SendMessage to "planner" (or "Chief of plans", its new name, if that isn\'t found), self-contained' in note
    assert "Chief of plans" not in session_note("planner", True, "Chief of plans")


UNPLACED = {"claudecode/toolUseId": "toolu_in_no_transcript_yet"}


async def test_a_message_from_a_claude_code_session_not_yet_placed_says_to_answer_the_session_it_names(
    tmp_path,
    world,  # noqa: F811
):
    # Claude Code often writes a call into its transcript only with its result (ADR-CV-109), so the
    # bridge can't name the sender yet; it still knows a Claude Code session sent it, which has an
    # inbox, unlike the claude.ai relay (ledger F519).
    sent, asked = await from_a_claude_code_session(
        tmp_path,
        world,
        ("message_active_session", {"session": "billing-ab", "message": "Go."}, UNPLACED),
        ("ask_active_session", {"session": "billing-ab", "message": "Done?", "wait_seconds": 0}, UNPLACED),
    )
    assert sent == f"Go.\n\n{unplaced_note(waits=False)}"
    assert "by a Claude Code session on this PC working for the owner" in sent
    assert "Answer by SendMessage to the session the message says it's from, by the name it gives," in sent
    assert "If it doesn't say, or that name doesn't reach it, answer in your reply text." in sent
    assert "can't receive a SendMessage" not in sent
    assert asked == f"Done?\n\n{unplaced_note(waits=True)}"
    assert "The session that asked is waiting for your reply text" in asked
    # A read cuts a relayed message short where its note starts, found by the first words they share.
    assert unplaced_note(waits=False).startswith(RELAYED_MESSAGE_NOTE[:30])


async def test_a_question_from_a_claude_code_session_is_answered_in_the_reply_text(tmp_path, world):  # noqa: F811
    # ask_active_session waits for the reply in the session's text, so a direct message would miss it.
    (asked,) = await from_a_claude_code_session(
        tmp_path,
        world,
        ("ask_active_session", {"session": "billing-ab", "message": "Done?", "wait_seconds": 0}, PLANNER),
    )
    assert asked.startswith("Done?\n\n[Sent through the claude-voice bridge by planner,")
    assert "planner is waiting for your reply text" in asked and "SendMessage" not in asked
    # The asker reads nothing else meanwhile: a question back would wait out both limits.
    assert "don't ask it anything first" in asked


async def test_a_reply_to_a_claude_code_session_does_not_hold_its_stop(tmp_path, world):  # noqa: F811
    # A Claude Code session gets its answer by direct message, as the note under its message says,
    # so the reply in the text isn't one it still has to read: the Coordinator had to pass
    # even_unread for every session it had messaged (owner, 2026-11-17, Agent paths decision 6).
    root, live = world
    desk = news.Desk(live, str(root / "billing"))
    planner = news.Desk(live, str(root / "billing"), name="planner", sid="sid-cc", pid=os.getppid())
    record = tmp_path / "projects" / project_key_for_directory(planner.cwd) / "sid-cc.jsonl"
    record.parent.mkdir(parents=True)
    record.write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "toolu_planner_1"}]}})
        + "\n",
        encoding="utf-8",
        newline="",
    )
    store = Store(tmp_path / "bridge.db")
    store.record_started("sid-1", "billing-ab", desk.cwd)
    stopped = []

    def stop_window(pid):
        stopped.append(pid)
        desk.gone()

    async with news.bridge(tmp_path, desk, store, planner, stop_window=stop_window) as url:
        http, client = news.conversation(url)
        async with http, client as c:
            sent = await c.call_tool(
                "message_active_session", {"session": "billing-ab", "message": "Go."}, meta=PLANNER
            )
            assert not sent.is_error, sent.content
            desk.transcript.append(news.turn("assistant", "Done, and told planner by direct message."))
            out = await news.stop_from_elsewhere(url, {"name": "billing-ab"})
    assert out["status"] == "stopped" and stopped == [desk.pid]
