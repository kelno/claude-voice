"""A news line on every result: how the sessions the relay follows stand, without a call of its own.

With several sessions running, a relay misses replies. Counting every unread message turned into
noise when one session posted many progress lines, and the relay stopped reading the line; a set
of every session ever touched went stale. So the relay follows a session from its message or
question (or a hand-off, follow_session) until it has read the turn that answers it, and only
three things are news: a finished turn it hasn't read, a waiting permission prompt, and a followed
session having ended. Every followed session gets a short entry even with nothing new, so
"nothing new" can't be mistaken for "not followed". A permission prompt shows for every session,
followed or not, since only the owner can answer it. Reading a session only moves the relay's read
mark; what the owner typed in a session is said when the relay next writes to it.
"""

import asyncio
import contextlib
import json
import os
import re
import socket
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn
from claude_agent_sdk import project_key_for_directory
from fakes import FakeClaude
from live_files import live_session, session_pid
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from test_server import TOKEN

from claude_voice import config, following
from claude_voice.oauth import OAuthProvider
from claude_voice.server import build_app, build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

RELAY_CHANNEL = "plugin:relay-channel:claude-voice"


def turn(role, text, origin=None, source=None):
    content = text if role == "user" else [{"type": "text", "text": text}]
    return SimpleNamespace(type=role, message={"content": content}, error=None, origin=origin, source=source)


class Desk:
    """A running session: its registry entry and its conversation."""

    def __init__(self, live, cwd, name="billing-ab", sid="sid-1", pid=None):
        self.live, self.cwd, self.name, self.sid = live, cwd, name, sid
        self.pid = session_pid(live, name) if pid is None else pid
        self.transcript = [turn("user", "earlier question", "human"), turn("assistant", "earlier answer")]
        self.set("idle")

    def set(self, status, waiting_for=None):
        entry = {"pid": self.pid, "sessionId": self.sid, "cwd": self.cwd, "name": self.name, "status": status}
        entry["statusUpdatedAt"] = time.time() * 1000
        if waiting_for:
            entry["waitingFor"] = waiting_for
        live_session(self.live, entry)

    def gone(self):
        (self.live / f"{self.pid}.json").unlink()


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "work"
    (root / "billing").mkdir(parents=True)
    live = tmp_path / "live"
    live.mkdir()
    return root, live


@contextlib.asynccontextmanager
async def bridge(tmp_path, desk, store, *others, lands=True, budget=5, read=None, **options):
    """The bridge over HTTP, as the Claude app reaches it, for one desk session or more; with
    `lands` false, a message said delivered never shows in the session's conversation; `budget`
    is how long a call may wait, its delivery included, so short only where a wait has to run out;
    `read` replaces how a conversation is read."""
    root = Path(desk.cwd).parent
    desks = {d.sid: d for d in (desk, *others)}

    async def deliver(name, text):
        # The relayed message lands in the session's conversation, marked as from another session.
        if lands:
            next(d for d in desks.values() if d.name == name).transcript.append(turn("user", text, "peer"))
        return {"delivered": True, "detail": "DELIVERED"}

    if store.get_setting("relay_handles") is None:
        # The handles the tests pass, as if the bridge had handed them out.
        store.set_setting("relay_handles", {h: {"used": time.time(), "sessions": {}} for h in KNOWN})
    listener = socket.create_server(("127.0.0.1", 0))  # held from here, so no other test takes its port
    port = listener.getsockname()[1]
    oauth = OAuthProvider(store, TOKEN, f"http://127.0.0.1:{port}", static_token=TOKEN)
    m = SessionManager(store, project_root=root, client_factory=FakeClaude())
    server = build_server(
        m,
        oauth=oauth,
        conversations=lambda **k: [],
        live_dir=desk.live,
        deliver=deliver,
        read_transcript=read or (lambda sid, directory: list(desks[sid].transcript)),
        poll_seconds=0.01,
        projects_dir=tmp_path / "projects",
        repo_config=config.Config(
            config.Repos(), config.Paths(None, None, None, None), None, budgets=config.Budgets({"default": budget})
        ),
        **options,
    )
    uv = uvicorn.Server(uvicorn.Config(build_app(server), log_level="warning"))
    task = asyncio.create_task(uv.serve(sockets=[listener]))
    while not uv.started:  # noqa: ASYNC110 - uvicorn exposes no event
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        uv.should_exit = True
        await task


@pytest.fixture
async def served(tmp_path, world):
    """The bridge with one desk session."""
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db")) as url:
        yield url, desk


@pytest.fixture
async def short_waits(tmp_path, world):
    """The bridge with one desk session, for a wait that has to run out."""
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), budget=0.3) as url:
        yield url, desk


def kept(tmp_path) -> dict[str, dict[str, Any]]:
    """The handles the bridge keeps, as its database holds them."""
    return Store(tmp_path / "bridge.db").get_setting("relay_handles") or {}


async def elsewhere(url, tool, **args):
    """One call from a conversation of its own: another relay, or this one's once the app opened it a
    new MCP session, since each carries its own id."""
    http, client = conversation(url)
    async with http, client as c:
        return await call(c, tool, **args)


def conversation(url):
    http = create_mcp_http_client(headers={"Authorization": f"Bearer {TOKEN}"})
    return http, Client(streamable_http_client(f"{url}/mcp", http_client=http), mode="legacy")


# The tools that take the relay's handle; the helper passes HANDLE to them unless a test says otherwise.
HANDLED = (
    "message_active_session",
    "ask_active_session",
    "read_session_output",
    "wait_for_session",
    "follow_session",
    "list_active_sessions",
)
HANDLE = "Juniper"
KNOWN = (HANDLE, "Rowan", "@kQzw")


async def call(client, name, **args):
    if name in HANDLED and "handle" not in args:
        args["handle"] = HANDLE
    args = {k: v for k, v in args.items() if v is not None}
    res = await client.call_tool(name, args)
    assert not res.is_error, res.content
    return res.structured_content


async def test_following_a_session_ends_once_its_finished_turn_is_read(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        later = await call(c, "list_active_sessions")
        read = await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        after = await call(c, "list_active_sessions")
    assert later["news"] == "[Juniper] billing-ab (idle): reply to you, read with after=1"
    assert list(later)[-1] != "news" and "news" in list(later)[:3]  # given before the result itself
    assert "news" not in read and "news" not in after  # read: following it ends


async def test_reading_a_session_does_not_follow_it(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "read_session_output", session="billing-ab")
        desk.set("busy")
        desk.transcript.append(turn("assistant", "Working on something else."))
        desk.set("idle")
        out = await call(c, "list_active_sessions")
    assert "news" not in out


async def test_a_reply_to_a_session_with_no_turns_yet_is_news_too(served):
    # Seen live: a relay started a session with no first message, then sent its brief; the
    # send returned next_after -1, and the reply never showed as news.
    url, desk = served
    desk.transcript = []
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "read_session_output", session="billing-ab")  # as start_active_session marks it
        sent = await call(c, "message_active_session", session="billing-ab", message="Here is your brief.")
        desk.transcript.append(turn("assistant", "Report: all done."))
        later = await call(c, "list_active_sessions")
    assert sent["next_after"] == -1
    assert later["news"] == "[Juniper] billing-ab (idle): reply to you, read with after=-1"


async def test_a_wait_without_after_gives_the_relay_all_it_has_not_read(served):
    # The owner's call: a wait never skips what the relay hasn't seen, so without `after` it
    # starts where the relay last read the session, not where the transcript ends.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Starting the export."))
        desk.transcript.append(turn("assistant", "Export done."))
        out = await call(c, "wait_for_session", session="billing-ab")
    assert [t["text"] for t in out["turns"]] == ["Starting the export.", "Export done."]
    assert out["reply"] == "Export done." and out["reply_final"] is True


async def test_a_wait_without_after_on_a_session_already_read_brings_nothing_old(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        out = await call(c, "wait_for_session", session="billing-ab")
    assert out["status"] == "idle" and out["reply"] == "" and out["turns"] == []


async def test_progress_while_the_session_works_is_not_news(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.set("busy")
        desk.transcript.append(turn("assistant", "Exporting the first table."))
        desk.transcript.append(turn("assistant", "Exporting the second table."))
        working = await call(c, "list_active_sessions")
        desk.transcript.append(turn("assistant", "Export done."))
        desk.set("idle")
        done = await call(c, "list_active_sessions")
    assert working["news"] == "[Juniper] billing-ab (busy): nothing new"
    assert done["news"] == "[Juniper] billing-ab (idle): reply to you, read with after=1"


async def test_a_question_still_unanswered_when_ask_returns_is_a_reply_later(short_waits):
    url, desk = short_waits
    http, client = conversation(url)
    async with http, client as c:
        asked = await call(c, "ask_active_session", session="billing-ab", message="Is the export done?")
        desk.transcript.append(turn("assistant", "Yes."))
        out = await call(c, "list_active_sessions")
    assert asked["status"] == "still_working"
    assert out["news"] == f"[Juniper] billing-ab (idle): reply to you, read with after={asked['next_after']}"


async def test_a_question_follows_its_session_from_its_delivery(short_waits):
    # A question may now wait up to the caller's limit, in the Claude app in the background; a wait
    # with no session named, made meanwhile, answered "nothing_to_wait_for", so the relay could tell
    # the owner nothing was pending while the session was answering (the branch's review, 2026-11-14).
    url, desk = short_waits
    http, client = conversation(url)
    async with http, client as c:
        desk.set("busy")
        asking = asyncio.create_task(call(c, "ask_active_session", session="billing-ab", message="Is it done?"))
        await asyncio.sleep(0.1)
        during = await call(c, "wait_for_session", wait_seconds=0.05)
        asked = await asking
    assert during["status"] == "still_working" and during["sessions"] == ["billing-ab"]
    assert asked["status"] == "still_working"


async def test_a_question_answered_in_its_own_result_leaves_its_session_unfollowed(served):
    # Followed from its delivery, the session stops being followed once the question's own result
    # shows the answer, as after a wait that shows it.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        desk.set("busy")
        asking = asyncio.create_task(call(c, "ask_active_session", session="billing-ab", message="Is it done?"))
        # The answer comes after the question has landed, not after a fixed time: under a loaded
        # suite the delivery can take longer than any short sleep.
        deadline = asyncio.get_running_loop().time() + 10
        while not any("Is it done?" in str(t.message["content"]) for t in desk.transcript):
            assert asyncio.get_running_loop().time() < deadline, "the question never landed"
            await asyncio.sleep(0.01)
        desk.transcript.append(turn("assistant", "Yes, it is."))
        desk.set("idle")
        asked = await asking
        out = await call(c, "wait_for_session")
    assert asked["status"] == "answered" and asked["reply"] == "Yes, it is."
    assert out["status"] == "nothing_to_wait_for"


async def test_a_question_that_never_reached_its_session_leaves_it_unfollowed(tmp_path, world):
    # Followed from its delivery, but the message never showed in the session's conversation: no
    # reply will come, so nothing is left to wait for.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), lands=False, receive_seconds=0.05) as url:
        http, client = conversation(url)
        async with http, client as c:
            asked = await call(c, "ask_active_session", session="billing-ab", message="Is it done?")
            out = await call(c, "wait_for_session")
    assert asked["status"] == "not_received"
    assert out["status"] == "nothing_to_wait_for"


async def test_a_send_to_a_session_the_owner_typed_in_since_the_last_read_says_so(served):
    # Said again when the relay writes to that session; the turn it started is also news while the
    # session is in a quiet follow (owner, 2026-11-13).
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Check the script.")
        desk.transcript.append(turn("assistant", "Checked."))
        await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        desk.transcript.append(turn("user", "I ran it myself.", "human"))  # on the phone, directly
        desk.transcript.append(turn("assistant", "Then it is done."))
        quiet = await call(c, "list_active_sessions")
        again = await call(c, "message_active_session", session="billing-ab", message="And the invoices?")
    assert quiet["news"] == "[Juniper] billing-ab (idle): new turn, started by the owner typing, read with after=3"
    assert "read_session_output(after=3)" in again["owner_typed"]


async def test_only_what_the_owner_typed_counts_as_theirs(served):
    # Seen live: a background task's completion note arrives as a user turn too, and was
    # counted as typed by the owner. Only a turn Claude Code marks "human" is the owner's.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Go.")
        desk.transcript.append(turn("assistant", "Gone."))
        await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        desk.transcript.append(turn("user", "<task-notification> done </task-notification>", "task-notification"))
        desk.transcript.append(turn("user", "From another session.", "peer"))
        desk.transcript.append(turn("user", "no origin recorded", None))
        desk.transcript.append(turn("assistant", "Noted."))
        out = await call(c, "message_active_session", session="billing-ab", message="Next.")
    assert "owner_typed" not in out


async def test_a_session_waiting_on_a_permission_prompt_is_news_even_unfollowed(served):
    url, desk = served
    desk.set("waiting", waiting_for="permission prompt")
    http, client = conversation(url)
    async with http, client as c:
        out = await call(c, "list_active_sessions")
    assert out["news"] == "[Juniper] billing-ab: waiting on a permission prompt"


async def test_a_followed_session_that_ended_says_so_once_then_leaves_the_line(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Wrap up.")
        desk.gone()
        ended = await call(c, "list_active_sessions")
        later = await call(c, "list_active_sessions")
    assert ended["news"] == "[Juniper] billing-ab: ended"  # it can't be read any more
    assert "news" not in later


async def test_a_session_that_ended_before_its_reply_was_read_says_so(served):
    # It can't be read any more; the relay can still resume it with attach_conversation.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Wrap up.")
        desk.transcript.append(turn("assistant", "Wrapped up."))
        desk.gone()
        out = await call(c, "list_active_sessions")
    assert out["news"] == "[Juniper] billing-ab: ended before you read its reply"


def closed_for_memory(path, short):
    """Claude Code's background manager closing a session to free memory, as its log says it."""
    path.write_text(
        f"[2026-11-13T00:19:50.365Z] [bg] bg retire {short}: settled, idle 2h [low memory]\n"
        f"[2026-11-13T00:19:50.969Z] [bg] bg settled {short} (done)\n",
        encoding="utf-8",
        newline="",
    )
    return path


async def test_a_session_claude_code_closed_for_low_memory_says_why_and_how_to_resume_it(tmp_path, world):
    # Seen 2026-11-13: eight sessions left the list at once and the relay was told nothing.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    log = closed_for_memory(tmp_path / "daemon.log", "sid-1")
    store = Store(tmp_path / "bridge.db")
    store.record_started("sid-1", "billing-ab", desk.cwd)
    async with bridge(tmp_path, desk, store, daemon_log=log) as url:
        http, client = conversation(url)
        async with http, client as c:
            await call(c, "message_active_session", session="billing-ab", message="Wrap up.")
            desk.gone()
            out = await call(c, "list_active_sessions")
            # A message would resume it (test_start); a read says why it can't.
            again = await c.call_tool("read_session_output", {"session": "billing-ab", "handle": HANDLE})
    assert out["news"] == (
        "[Juniper] billing-ab: ended, closed by Claude Code for low memory, and attach_conversation resumes it"
    )
    assert again.is_error
    text = again.content[0].text
    assert "closed by Claude Code for low memory" in text
    assert "attach_conversation with claude_session_id sid-1" in text


async def test_a_session_that_is_not_running_points_to_attach_conversation(served):
    url, desk = served
    desk.gone()
    http, client = conversation(url)
    async with http, client as c:
        out = await c.call_tool("message_active_session", {"session": "billing-ab", "message": "Hi", "handle": HANDLE})
    assert out.is_error and "attach_conversation" in out.content[0].text


async def test_two_sessions_are_set_apart_in_one_line(served):
    url, desk = served
    other = Desk(desk.live, desk.cwd, name="ledger, cut-over", sid="sid-2")
    other.set("waiting", waiting_for="permission prompt")
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Go.")
        desk.transcript.append(turn("assistant", "Gone."))
        out = await call(c, "list_active_sessions")
    news = "[Juniper] billing-ab (idle): reply to you, read with after=1"
    assert out["news"] == f"{news} | ledger, cut-over: waiting on a permission prompt"


async def test_a_session_handed_over_is_followed_until_any_turn_it_finishes(served):
    # "Tell me when it's done": the owner hands over a session they are driving themselves, so a
    # turn answering their own typing counts.
    url, desk = served
    desk.set("busy")
    http, client = conversation(url)
    async with http, client as c:
        handed = await call(c, "follow_session", session="billing-ab")
        working = await call(c, "list_active_sessions")
        desk.transcript.append(turn("user", "Start on the invoices.", "human"))
        desk.transcript.append(turn("assistant", "Invoices done."))
        desk.set("idle")
        done = await call(c, "list_active_sessions")
    assert handed["status"] == "following"
    assert working["news"] == "[Juniper] billing-ab (busy): nothing new"  # what came before isn't news
    assert done["news"] == "[Juniper] billing-ab (idle): reply to you, read with after=1"


async def test_a_session_handed_over_at_rest_is_already_done_not_followed(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        handed = await call(c, "follow_session", session="billing-ab")
        out = await call(c, "list_active_sessions")
    assert handed["status"] == "already_done"
    assert "news" not in out


async def test_a_session_whose_transcript_has_not_been_written_for_minutes_is_at_rest(served, tmp_path):
    # Its turn ended on a tool's result, refused at the PC or stopped mid-turn: taken for still
    # writing its last words (ledger F250), it would be followed for a reply that never comes.

    url, desk = served
    result = [{"type": "tool_result", "tool_use_id": "t1", "content": "refused"}]
    desk.transcript.append(
        SimpleNamespace(type="user", message={"content": result}, error=None, origin=None, source=None)
    )
    path = tmp_path / "projects" / project_key_for_directory(desk.cwd) / "sid-1.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("{}\n", encoding="utf-8", newline="")
    hour_ago = time.time() - 3600
    os.utime(path, (hour_ago, hour_ago))
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "list_active_sessions")
        handed = await call(c, "follow_session", session="billing-ab")
    assert handed["status"] == "already_done"


async def test_the_rest_of_a_turn_read_part_way_is_not_shown_after_a_later_message(served):
    # Only a turn that ran on, from the relay's last read until its send, is the reply it skipped:
    # history it chose not to read further, or a turn another message cut short, is not.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "I'm writing it now."))
        await call(c, "wait_for_session")
        desk.transcript.append(turn("assistant", "Here is the full proposal."))
        desk.transcript.append(turn("user", "Rename the branch."))  # the owner, at the PC
        desk.transcript.append(turn("assistant", "Branch renamed."))
        await call(c, "message_active_session", session="billing-ab", message="Send it to the team.")
        desk.transcript.append(turn("assistant", "Sent to the team."))
        out = await call(c, "wait_for_session")
    assert [t["text"] for t in out["turns"] if t["role"] == "assistant"] == ["Sent to the team."]


async def test_following_can_be_stopped(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        stopped = await call(c, "follow_session", session="billing-ab", follow=False)
        desk.transcript.append(turn("assistant", "Export done."))
        out = await call(c, "list_active_sessions")
    assert stopped["status"] == "not_followed"
    assert "news" not in out


async def test_a_new_conversation_and_a_restarted_bridge_follow_the_same_sessions(tmp_path, world):
    # The relay is one role across calls: after a bridge restart, which leaves the voice call
    # running, or in a new call, it still needs the reply to the message sent before.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db")) as url:
        http, client = conversation(url)
        async with http, client as c:
            await call(c, "message_active_session", session="billing-ab", message="Run the export.")
    desk.transcript.append(turn("assistant", "Export done."))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db")) as url:
        http, client = conversation(url)
        async with http, client as c:
            out = await call(c, "list_active_sessions")
    assert out["news"] == "[Juniper] billing-ab (idle): reply to you, read with after=1"


async def test_nothing_followed_and_no_prompt_means_no_news_field(served):
    url, _ = served
    http, client = conversation(url)
    async with http, client as c:
        out = await call(c, "list_active_sessions")
    assert "news" not in out


async def test_a_reply_stays_news_when_the_relay_sends_again_before_reading_it(served):
    # Seen live (F36): the relay sent several messages in a row without reading; a report ended
    # between two of them, and every send said "nothing new", since a send marked all before it
    # read. Only a read marks a reply read, and a reply followed by a later message has ended.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        first = await call(c, "message_active_session", session="billing-ab", message="How big is it?")
        desk.transcript.append(turn("assistant", "Round 5 done; three items wait on the owner."))
        desk.set("busy")
        again = await call(c, "message_active_session", session="billing-ab", message="Move it to Archive.")
        later = await call(c, "list_active_sessions")
    assert again["next_after"] == 3  # the report is turn 3, before the new message
    news = f"[Juniper] billing-ab (busy): reply to you, read with after={first['next_after']}"
    assert again["news"] == later["news"] == news


async def test_after_a_read_a_new_send_waits_only_for_its_own_reply(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        first = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        await call(c, "read_session_output", session="billing-ab", after=first["next_after"])
        desk.set("busy")
        again = await call(c, "message_active_session", session="billing-ab", message="Now the invoices.")
        desk.transcript.append(turn("assistant", "Invoices done."))
        desk.set("idle")
        done = await call(c, "list_active_sessions")
    assert again["news"] == "[Juniper] billing-ab (busy): nothing new"
    assert done["news"] == f"[Juniper] billing-ab (idle): reply to you, read with after={again['next_after']}"


# The next step, at the end of a result: the relay slipped on the guide's Waiting rules (offering
# to check instead of checking, stopping the wait early; ledger F58), so the result says the
# situation and what follows, in the states where something does.


async def test_a_session_still_on_the_relays_message_says_to_wait_again(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.set("busy")
        desk.transcript.append(turn("assistant", "Exporting the second table."))
        out = await call(c, "list_active_sessions")
    step = out["next_step"]
    assert step.startswith("billing-ab has been on your message for ")
    assert '(latest: "Exporting the second table.")' in step
    assert "call wait_for_session again now" in step
    assert list(out)[-1] == "next_step"  # after the result itself


async def test_a_finished_turn_not_yet_read_says_to_read_it(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        out = await call(c, "list_active_sessions")
    assert out["next_step"].startswith("billing-ab has finished its turn, so read it")


async def test_unread_replies_end_the_next_step_with_one_subject_per_turn_once(tmp_path, world):
    # The relay told the owner several replies in one spoken turn (ledger F474): when replies
    # wait, the next step says once, at its end, to bring them one subject at a time.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    other = Desk(live, str(root / "billing"), name="ledger", sid="sid-2", pid=os.getppid())  # its own process
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), other) as url:
        http, client = conversation(url)
        async with http, client as c:
            await call(c, "message_active_session", session="billing-ab", message="Run the export.")
            await call(c, "message_active_session", session="ledger", message="Close the month.")
            working = await call(c, "list_active_sessions")
            desk.transcript.append(turn("assistant", "Export done."))
            other.transcript.append(turn("assistant", "Month closed."))
            out = await call(c, "list_active_sessions")
    step = out["next_step"]
    assert "billing-ab has finished its turn" in step and "ledger has finished its turn" in step
    assert step.count("Tell the owner one subject per turn") == 1
    assert step.endswith("bring each as its own turn once that subject is done or they ask.")
    assert "one subject per turn" not in working.get("next_step", "")  # nothing unread yet


async def test_a_session_paused_on_the_owner_is_told_once_not_waited_on(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Delete the old exports.")
        desk.set("waiting", waiting_for="permission prompt")
        first = await call(c, "list_active_sessions")
        second = await call(c, "list_active_sessions")
    assert first["next_step"].startswith("billing-ab is paused on a permission prompt only the owner can answer")
    assert "next_step" not in second
    assert second["news"] == "[Juniper] billing-ab: waiting on a permission prompt"  # still named until answered


async def test_a_session_that_asks_its_user_before_it_wrote_anything_is_paused_on_the_owner(served, tmp_path):
    """It counted as still working, so a wait on every followed session never returned, and one on it
    by name returned at once and said to wait again."""
    url, desk = served
    path = tmp_path / "projects" / project_key_for_directory(desk.cwd) / f"{desk.sid}.jsonl"
    path.parent.mkdir(parents=True)
    asks = {"questions": [{"question": "Which month?", "options": [{"label": "May"}]}]}
    ask = {"type": "tool_use", "id": "t1", "name": "AskUserQuestion", "input": asks}
    path.write_text(
        json.dumps({"type": "assistant", "message": {"content": [ask]}}) + "\n", encoding="utf-8", newline=""
    )
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Close the month.")
        desk.set("waiting", waiting_for="input needed")
        first = await call(c, "wait_for_session")
        second = await call(c, "wait_for_session")
        desk.set("busy")
        await call(c, "list_active_sessions")
        desk.transcript.append(turn("assistant", "May is closed."))
        with path.open("a", encoding="utf-8", newline="") as on_disk:
            on_disk.write("{}\n")  # turns are read again once the file has grown
        desk.set("idle")
        answered = await call(c, "wait_for_session")
    assert first["status"] == "needs_choice" and first["question"]["text"] == "Which month?"
    assert first["next_step"].startswith("billing-ab is paused on a question only the owner can answer: Which month?")
    assert second["status"] == "nothing_to_wait_for"
    assert answered["reply"] == "May is closed."


@pytest.mark.parametrize("lands", [True, False])
async def test_a_turn_that_ended_with_nothing_written_is_no_longer_waited_for(tmp_path, world, monkeypatch, lands):
    """Interrupted, or stopped midway, a turn leaves no reply: the relay was told to wait again for ever,
    and a wait on every followed session never returned."""
    monkeypatch.setattr(following, "SILENT_SECONDS", 0.05)
    monkeypatch.setattr(following, "SILENT_UNLANDED_SECONDS", 0.05)
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), lands=lands, budget=2) as url:
        http, client = conversation(url)
        async with http, client as c:
            await call(c, "message_active_session", session="billing-ab", message="Run the export.")
            desk.set("busy")
            await call(c, "list_active_sessions")
            desk.set("idle")
            out = await call(c, "wait_for_session")
            later = await call(c, "list_active_sessions")
            desk.transcript.append(turn("user", "Go on.", "human"))
            desk.transcript.append(turn("assistant", "Export done."))
            woken = await call(c, "wait_for_session")
    assert out["status"] == "idle" and out["session"] == "billing-ab" and out["reply"] == ""
    assert out["news"] == "[Juniper] billing-ab (idle): its turn ended without a reply"
    assert out["next_step"].startswith("billing-ab's turn ended and it wrote nothing after your message")
    assert "every reply" not in out["next_step"]
    assert "news" not in later and "next_step" not in later
    assert woken["reply"] == "Export done."


def silent(mark, now, turns=(), **more):
    return following.follow_state(list(turns), mark, "idle", now, **more)[0]


def test_a_turn_worked_between_two_looks_is_not_taken_for_a_rest():
    """Seen at rest as its message was sent, a session that worked with nobody looking, and was listed idle
    a moment before its words were on disk, was said to have ended its turn without a reply."""
    mark = {"sent": -1, "seen": -1, "replied": False, "probe": "Run it."}
    landed = [{"role": "user", "text": "Run it.", "origin": "peer"}]
    assert silent(mark, 100, landed) == "working"
    assert silent(mark, 110, landed, rests_since=109.0) == "working"  # listed idle a second ago
    assert silent(mark, 113, landed, rests_since=109.0) == "silent"


def test_a_message_that_lands_late_starts_the_count_again():
    mark = {"sent": -1, "seen": -1, "replied": False, "probe": "Run it."}
    landed = [{"role": "user", "text": "Run it.", "origin": "peer"}]
    assert silent(mark, 100) == "working" and silent(mark, 110) == "working"
    assert silent(mark, 111, landed) == "working"  # Claude Code lists the turn it starts a moment later
    assert silent(mark, 115, landed) == "silent"


async def test_a_second_question_is_told_as_the_first_was(served, tmp_path):
    """Answered and asked something else with no call from the relay in between, the session was said to
    leave nothing to wait for and nothing to tell."""
    url, desk = served
    path = tmp_path / "projects" / project_key_for_directory(desk.cwd) / f"{desk.sid}.jsonl"
    path.parent.mkdir(parents=True)

    def asks(question, number):
        block = {"type": "tool_use", "id": number, "name": "AskUserQuestion", "input": {"questions": [question]}}
        with path.open("a", encoding="utf-8", newline="") as f:
            f.write(json.dumps({"type": "assistant", "message": {"content": [block]}}) + "\n")
        desk.set("waiting", waiting_for="input needed")

    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Close the month.")
        asks({"question": "Which month?"}, "t1")
        first = await call(c, "wait_for_session")
        await asyncio.sleep(0.01)
        asks({"question": "Which year?"}, "t2")
        second = await call(c, "wait_for_session")
    assert "only the owner can answer: Which month? Tell the owner once" in first["next_step"]
    assert "only the owner can answer: Which year? Tell the owner once" in second["next_step"]


async def test_a_session_waiting_on_the_owner_is_not_followed_by_nothing_to_tell_them(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Delete the old exports.")
        desk.set("waiting", waiting_for="permission prompt")
        out = await call(c, "wait_for_session")
    assert out["next_step"].endswith("Nothing else is left to follow; billing-ab waits on the owner's answer.")
    assert "every reply is read" not in out["next_step"] and "no need to tell" not in out["next_step"]


async def test_a_wait_by_name_and_the_news_agree_on_a_turn_that_ended_silent(tmp_path, world, monkeypatch):
    """The wait gave idle while the next step said to wait again, three times over."""
    monkeypatch.setattr(following, "SILENT_SECONDS", 1.5)
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db")) as url:
        http, client = conversation(url)
        async with http, client as c:
            sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
            desk.set("busy")
            await call(c, "list_active_sessions")
            desk.set("idle")
            out = await call(c, "wait_for_session", session="billing-ab", after=sent["next_after"])
    assert out["status"] == "idle" and out["next_step"].startswith("billing-ab's turn ended and it wrote nothing")


async def test_a_wait_by_name_without_after_waits_for_the_reply_a_follow_expects(tmp_path, world, monkeypatch):
    monkeypatch.setattr(following, "SILENT_SECONDS", 1.5)
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db")) as url:
        http, client = conversation(url)
        async with http, client as c:
            await call(c, "message_active_session", session="billing-ab", message="Run the export.")
            out = await call(c, "wait_for_session", session="billing-ab")
    assert out["status"] == "idle" and out["next_step"].startswith("billing-ab's turn ended and it wrote nothing")


@pytest.mark.parametrize("given", [False, True])
async def test_a_wait_by_name_does_not_end_on_a_message_older_than_the_relay_s(short_waits, given):
    """The end of the turn before came back as the final reply to a message the session had just been
    sent, beside a next step to wait for its reply."""
    url, desk = short_waits
    http, client = conversation(url)
    async with http, client as c:
        first = await call(c, "message_active_session", session="billing-ab", message="First.")
        desk.transcript.append(turn("assistant", "Looking."))
        await call(c, "read_session_output", session="billing-ab", after=first["next_after"])
        desk.transcript.append(turn("assistant", "First done."))
        second = await call(c, "message_active_session", session="billing-ab", message="Second?")
        after = {"after": second["next_after"]} if given else {}
        early = await call(c, "wait_for_session", session="billing-ab", **after)
        desk.transcript.append(turn("assistant", "Second answer."))
        out = await call(c, "wait_for_session", session="billing-ab", **after)
    assert early["status"] == "still_working" and early["reply_final"] is False
    assert out["reply"] == "Second answer." and out["reply_final"] is True


async def test_a_silent_end_gives_no_earlier_message_as_its_reply(tmp_path, world, monkeypatch):
    monkeypatch.setattr(following, "SILENT_SECONDS", 0.05)
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), budget=1) as url:
        http, client = conversation(url)
        async with http, client as c:
            sent = await call(c, "message_active_session", session="billing-ab", message="The first thing.")
            desk.transcript.append(turn("assistant", "Looking."))
            await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
            desk.transcript.append(turn("assistant", "The first thing is done."))
            await call(c, "message_active_session", session="billing-ab", message="Now delete the backups?")
            await asyncio.sleep(0.1)
            out = await call(c, "wait_for_session")
    assert out["reply"] == "" and out["reply_final"] is False
    assert [t["text"] for t in out["turns"]] == ["The first thing is done."]


async def test_a_session_handed_over_that_ends_silent_is_read_before_the_owner_is_told(tmp_path, world, monkeypatch):
    monkeypatch.setattr(following, "SILENT_UNLANDED_SECONDS", 0.05)
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), budget=1) as url:
        http, client = conversation(url)
        async with http, client as c:
            desk.transcript.append(turn("user", "Do the export", "human"))
            desk.transcript.append(turn("assistant", "All is exported, tidying up."))
            desk.set("busy")
            await call(c, "follow_session", session="billing-ab")
            desk.set("idle")
            out = await call(c, "wait_for_session")
    assert "wrote nothing since you began following it" in out["next_step"]
    assert "your message" not in out["next_step"]


async def test_a_session_at_rest_a_moment_before_its_reply_is_still_waited_for(short_waits):
    url, _desk = short_waits
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        out = await call(c, "wait_for_session")
    assert out["status"] == "still_working"


async def test_the_result_where_following_ends_says_there_is_nothing_left_to_follow(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        await call(c, "list_active_sessions")
        read = await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        later = await call(c, "list_active_sessions")
    assert read["next_step"] == (
        "Nothing is left to follow, because every reply is read. There's no need to tell the owner."
    )
    assert "next_step" not in later


async def test_a_follow_that_ends_on_a_session_still_working_says_more_may_come(short_waits):
    # The reply to the relay is read, but the owner typed in the session meanwhile and it is on
    # that turn now: "nothing left to follow" made the relay stop reading what came next (F123).
    url, desk = short_waits
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        desk.transcript.append(turn("user", "Done", "human"))
        desk.set("busy")
        out = await call(c, "wait_for_session", session="billing-ab", after=sent["next_after"])
    assert out["status"] == "still_working"
    assert "Nothing is left to follow" not in out["next_step"]
    assert "billing-ab is still at work after its reply to you" in out["next_step"]
    assert 'wait_for_session(session="billing-ab")' in out["next_step"]


async def test_nothing_followed_means_no_next_step(served):
    url, _ = served
    http, client = conversation(url)
    async with http, client as c:
        out = await call(c, "list_active_sessions")
    assert "next_step" not in out


# One wait for all followed sessions: wait_for_session with no session named.


async def test_a_wait_on_all_followed_sessions_returns_at_the_first_with_news(tmp_path, world):
    root, live = world
    desk = Desk(live, str(root / "billing"))
    other = Desk(live, str(root / "billing"), name="ledger", sid="sid-2", pid=os.getppid())  # its own process
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), other) as url:
        http, client = conversation(url)
        async with http, client as c:
            await call(c, "message_active_session", session="billing-ab", message="Run the export.")
            await call(c, "message_active_session", session="ledger", message="Close the month.")
            desk.set("busy")
            other.transcript.append(turn("assistant", "Month closed."))
            out = await call(c, "wait_for_session")
            later = await call(c, "list_active_sessions")
    assert out["session"] == "ledger" and out["reply"] == "Month closed." and out["reply_final"] is True
    assert later["news"] == "[Juniper] billing-ab (busy): nothing new"  # ledger's reply was read: no longer followed


async def test_a_reply_written_between_the_relay_s_last_read_and_its_next_send_is_read_too(served):
    # The relay read a turn's first words, the turn's full reply came, and the relay sent again
    # before reading it: the next wait began after that send and skipped the reply (ledger F250).
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "I'm writing it now."))
        await call(c, "wait_for_session")
        await call(c, "list_active_sessions")
        desk.transcript.append(turn("assistant", "Here is the full proposal."))
        await call(c, "message_active_session", session="billing-ab", message="Your turn ended mid-way.")
        desk.transcript.append(turn("assistant", "The draft is done."))
        out = await call(c, "wait_for_session")
    assert [t["text"] for t in out["turns"] if t["role"] == "assistant"] == [
        "Here is the full proposal.",
        "The draft is done.",
    ]
    assert out["reply"] == "The draft is done."


async def test_a_question_shows_the_unread_rest_of_the_turn_the_relay_last_read(served):
    # As for a message (ledger F250), but asked: the question's result moved the read mark to its
    # reply, past the full proposal the relay had never seen, which no later read showed.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "I'm writing it now."))
        await call(c, "wait_for_session")
        desk.transcript.append(turn("assistant", "Here is the full proposal."))
        desk.set("busy")
        asking = asyncio.create_task(call(c, "ask_active_session", session="billing-ab", message="Is it done?"))
        deadline = asyncio.get_running_loop().time() + 10
        while not any("Is it done?" in str(t.message["content"]) for t in desk.transcript):
            assert asyncio.get_running_loop().time() < deadline, "the question never landed"
            await asyncio.sleep(0.01)
        desk.transcript.append(turn("assistant", "Yes, it is done."))
        desk.set("idle")
        asked = await asking
        after = await call(c, "wait_for_session")
    assert [t["text"] for t in asked["turns"]] == ["Here is the full proposal.", "Yes, it is done."]
    assert asked["reply"] == "Yes, it is done." and asked["reply_final"] is True
    assert after["status"] == "nothing_to_wait_for"


async def ask_and_answer(c, desk, question, answer, before_question=()):
    """Ask a busy session, and once the question lands, put `before_question` just ahead of it, as
    Claude Code does when it holds a message until the turn running ends; then answer it."""
    desk.set("busy")
    asking = asyncio.create_task(call(c, "ask_active_session", session="billing-ab", message=question))
    deadline = asyncio.get_running_loop().time() + 10
    while not any(question in str(t.message["content"]) for t in desk.transcript):
        assert asyncio.get_running_loop().time() < deadline, "the question never landed"
        await asyncio.sleep(0.01)
    at = next(i for i, t in enumerate(desk.transcript) if question in str(t.message["content"]))
    desk.transcript[at:at] = [turn("assistant", text) for text in before_question]
    desk.transcript.append(turn("assistant", answer))
    desk.set("idle")
    return await asking


async def test_a_question_shows_the_unread_rest_after_a_send_made_while_it_was_unread(served):
    # The relay sent again while the rest of the turn was unread: a wait shows that rest, and so
    # does a question (the branch's review, 2026-11-30).
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "I'm writing it now."))
        await call(c, "wait_for_session")
        desk.transcript.append(turn("assistant", "Here is the full proposal."))
        await call(c, "message_active_session", session="billing-ab", message="Your turn ended mid-way.")
        desk.transcript.append(turn("assistant", "The draft is done."))
        asked = await ask_and_answer(c, desk, "Is it sent?", "Not yet.")
        after = await call(c, "wait_for_session")
    assert [t["text"] for t in asked["turns"]] == ["Here is the full proposal.", "The draft is done.", "Not yet."]
    assert after["status"] == "nothing_to_wait_for"


async def test_a_question_shows_the_reply_to_a_message_the_relay_never_waited_on(served):
    # Sent, then asked something else at once, as a relay does by voice: the first reply was never read.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done, 3 errors."))
        asked = await ask_and_answer(c, desk, "Is the draft sent?", "Yes, sent.")
    assert [t["text"] for t in asked["turns"]] == ["Export done, 3 errors.", "Yes, sent."]
    assert asked["before_question"] == 1  # the first turn shown came before the question


async def test_the_unread_turn_s_final_words_come_whole_in_a_question_s_result(served):
    # The rest the relay hadn't read is most often the turn's full report (ledger F250): cut to
    # max_chars and then marked read, its body was lost (the branch's second review, 2026-11-30).
    url, desk = served
    http, client = conversation(url)
    proposal = "The full proposal: " + "word " * 600
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "I'm writing it now."))
        await call(c, "wait_for_session")
        desk.transcript.append(turn("assistant", proposal))
        asked = await ask_and_answer(c, desk, "Is it done?", "Yes, it is done.")
    assert asked["turns"][0]["text"] == proposal


async def test_a_question_s_result_keeps_only_the_newest_unread_turns_and_says_where_the_rest_is(served):
    # A turn often writes dozens of messages between its tool calls: all of them in one result
    # flooded the voice relay (the branch's second review, 2026-11-30).
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        for i in range(25):
            desk.transcript.append(turn("assistant", f"step {i}"))
        asked = await ask_and_answer(c, desk, "Is the draft sent?", "Yes, sent.")
    shown = [t["text"] for t in asked["turns"]]
    assert shown == [f"step {i}" for i in range(15, 25)] + ["Yes, sent."]
    assert asked["before_question"] == 10
    assert asked["earlier_left"] == 15 and "read_session_output" in asked["earlier_note"]


async def test_unread_messages_a_question_leaves_out_are_in_its_next_step(served):
    # The relay acts on next_step, which said every reply was read and not to tell the owner,
    # while earlier_note said some weren't shown (the branch's third review, 2026-11-30).
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        for i in range(12):
            desk.transcript.append(turn("assistant", f"step {i}"))
        asked = await ask_and_answer(c, desk, "Is the draft sent?", "Yes, sent.")
    assert asked["earlier_note"] in asked["next_step"]
    assert "every reply is read" not in asked["next_step"]


async def test_every_unread_turn_s_final_words_come_whole_in_a_question_s_result(served):
    # The unread rest can span two turns: the first one's report came back cut to max_chars and was
    # marked read (the branch's third review, 2026-11-30).
    url, desk = served
    http, client = conversation(url)
    proposal = "The full proposal: " + "word " * 600
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "I'm writing it now."))
        await call(c, "wait_for_session")
        desk.transcript.append(turn("assistant", proposal))
        await call(c, "message_active_session", session="billing-ab", message="Your turn ended mid-way.")
        desk.transcript.append(turn("assistant", "The draft is done."))
        asked = await ask_and_answer(c, desk, "Is it sent?", "Not yet.")
    assert [t["text"] for t in asked["turns"]] == [proposal, "The draft is done.", "Not yet."]


async def test_a_question_shows_what_a_busy_session_wrote_before_the_question_landed(served):
    # Claude Code holds a message to a busy session until its turn ends: the rest of that turn lands
    # between the relay's look and its question.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "I'm writing it now."))
        await call(c, "wait_for_session")
        asked = await ask_and_answer(
            c, desk, "Is it done?", "Yes, it is done.", before_question=["Here is the full proposal."]
        )
        after = await call(c, "wait_for_session")
    assert [t["text"] for t in asked["turns"]] == ["Here is the full proposal.", "Yes, it is done."]
    assert after["status"] == "nothing_to_wait_for"


async def test_a_question_leaves_turns_another_message_started_unshown(served):
    # Only the rest of the turn the relay was reading is the relay's: what the owner then asked the
    # session at the PC, and its answer, are not.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "Here is the draft."))
        await call(c, "wait_for_session")
        desk.transcript.append(turn("user", "Rename the branch."))  # the owner, at the PC
        desk.transcript.append(turn("assistant", "Branch renamed."))
        desk.set("busy")
        asking = asyncio.create_task(call(c, "ask_active_session", session="billing-ab", message="Is it sent?"))
        deadline = asyncio.get_running_loop().time() + 10
        while not any("Is it sent?" in str(t.message["content"]) for t in desk.transcript):
            assert asyncio.get_running_loop().time() < deadline, "the question never landed"
            await asyncio.sleep(0.01)
        desk.transcript.append(turn("assistant", "Not yet."))
        desk.set("idle")
        asked = await asking
    assert [t["text"] for t in asked["turns"]] == ["Not yet."]


async def test_a_question_not_in_view_shows_what_the_session_wrote_before_its_final_words(tmp_path, world):
    # The question never showed in the transcript, so its answer can't be told from the end of an
    # earlier turn, and only the final words came as the reply: what came before them since the
    # question was sent was neither shown nor named, though the read mark passed over it (the
    # review of 2026-12-05).
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), lands=False) as url:
        http, client = conversation(url)
        async with http, client as c:
            desk.set("busy")
            asking = asyncio.create_task(call(c, "ask_active_session", session="billing-ab", message="Is it sent?"))
            await asyncio.sleep(0.2)
            desk.transcript.append(turn("assistant", "Checking the outbox."))
            desk.transcript.append(turn("assistant", "Not yet: it is queued."))
            desk.set("idle")
            asked = await asking
    assert asked["status"] == "answered", asked
    assert [t["text"] for t in asked["turns"]] == ["Checking the outbox.", "Not yet: it is queued."]
    assert asked["reply"] == "Not yet: it is queued."


async def test_a_question_not_in_view_cuts_what_came_before_its_final_words_like_any_turn(tmp_path, world):
    # Kept whole, ten such messages could make 120,000 characters in one result read aloud (the
    # second review of 2026-12-05): only the final words come whole.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), lands=False) as url:
        http, client = conversation(url)
        async with http, client as c:
            desk.set("busy")
            asking = asyncio.create_task(
                call(c, "ask_active_session", session="billing-ab", message="Is it sent?", max_chars=40)
            )
            await asyncio.sleep(0.2)
            desk.transcript.append(turn("assistant", "Checking the outbox. " * 10))
            desk.transcript.append(turn("assistant", "Not yet: it is queued."))
            desk.set("idle")
            asked = await asking
    first = asked["turns"][0]["text"]
    assert first.startswith("Checking the outbox.") and len(first) < 100
    assert asked["reply"] == "Not yet: it is queued."


async def test_a_wait_from_a_send_s_next_after_shows_the_unread_rest_of_the_turn_the_relay_last_read(served):
    # message_active_session tells the relay to wait with after=next_after, the point of its send:
    # the rest of the turn it had read part of comes before that point, and was skipped, then
    # counted as read, and the next wait said every reply was read (review of 2026-12-05).
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "I'm writing it now."))
        await call(c, "wait_for_session")
        desk.transcript.append(turn("assistant", "Here is the full proposal."))
        sent = await call(c, "message_active_session", session="billing-ab", message="Your turn ended mid-way.")
        desk.transcript.append(turn("assistant", "The draft is done."))
        out = await call(c, "wait_for_session", session="billing-ab", after=sent["next_after"])
    assert [t["text"] for t in out["turns"]] == ["Here is the full proposal.", "The draft is done."]
    assert out["reply"] == "The draft is done."


async def test_a_read_from_a_send_s_next_after_shows_the_unread_rest_of_the_turn_too(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "I'm writing it now."))
        await call(c, "wait_for_session")
        desk.transcript.append(turn("assistant", "Here is the full proposal."))
        sent = await call(c, "message_active_session", session="billing-ab", message="Your turn ended mid-way.")
        desk.transcript.append(turn("assistant", "The draft is done."))
        out = await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
    assert [t["text"] for t in out["turns"] if t["role"] == "assistant"] == [
        "Here is the full proposal.",
        "The draft is done.",
    ]


async def test_a_wait_from_a_later_send_s_next_after_shows_the_unread_reply_to_the_earlier_one(served):
    # The relay sent again before reading the reply to its first message: the wait from the second
    # send's point skipped that reply and counted it as read (second review of 2026-12-05).
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "Here is the draft."))
        sent = await call(c, "message_active_session", session="billing-ab", message="Also add the dates.")
        desk.transcript.append(turn("assistant", "Dates added."))
        out = await call(c, "wait_for_session", session="billing-ab", after=sent["next_after"])
    assert [t["text"] for t in out["turns"]] == ["Here is the draft.", "Dates added."]
    assert out["reply"] == "Dates added."


async def test_a_wait_from_a_send_s_next_after_shows_no_turns_another_message_started(served):
    # Only the rest of the turn the relay was reading: once the owner typed at the PC, what came
    # before the send is theirs, as for a wait with no session named.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "Here is the draft."))
        await call(c, "wait_for_session")
        desk.transcript.append(turn("user", "Rename the branch."))  # the owner, at the PC
        desk.transcript.append(turn("assistant", "Branch renamed."))
        sent = await call(c, "message_active_session", session="billing-ab", message="Send it to the team.")
        desk.transcript.append(turn("assistant", "Sent to the team."))
        out = await call(c, "wait_for_session", session="billing-ab", after=sent["next_after"])
    assert [t["text"] for t in out["turns"]] == ["Sent to the team."]


async def test_turns_after_the_relay_s_last_read_that_another_message_started_stay_unshown(served):
    # Only the rest of the turn the relay was reading is unread news: what the owner, or another
    # relay, then asked the session at the PC and got answered is theirs, not the relay's.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
        desk.transcript.append(turn("assistant", "Here is the draft."))
        await call(c, "wait_for_session")
        desk.transcript.append(turn("user", "Rename the branch."))  # the owner, at the PC
        desk.transcript.append(turn("assistant", "Branch renamed."))
        await call(c, "message_active_session", session="billing-ab", message="Send it to the team.")
        desk.transcript.append(turn("assistant", "Sent to the team."))
        out = await call(c, "wait_for_session")
    assert [t["text"] for t in out["turns"] if t["role"] == "assistant"] == ["Sent to the team."]


async def test_a_reply_written_between_the_relay_s_last_read_and_its_next_send_holds_a_stop(tmp_path, world):
    # The relay sent again before reading the turn's full reply: until it reads it, a stop would lose it.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    stopped = []
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), stop_window=stopped.append) as url:
        http, client = conversation(url)
        async with http, client as c:
            await call(c, "message_active_session", session="billing-ab", message="Where is the draft?")
            desk.transcript.append(turn("assistant", "I'm writing it now."))
            await call(c, "wait_for_session")
            desk.transcript.append(turn("assistant", "Here is the full proposal."))
            await call(c, "message_active_session", session="billing-ab", message="Your turn ended mid-way.")
            refused = await stop_from_elsewhere(url, {"name": "billing-ab"})
    # Read from after "I'm writing it now.", turn 3: the desk starts with two turns of its own.
    assert refused["status"] == "reply_unread" and refused["read_from"] == 3 and stopped == []


async def test_a_wait_on_all_followed_sessions_runs_out_while_they_work(short_waits):
    url, desk = short_waits
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.set("busy")
        out = await call(c, "wait_for_session")
    assert out["status"] == "still_working" and out["sessions"] == ["billing-ab"]
    assert "call wait_for_session again now" in out["next_step"]


async def test_a_wait_with_nothing_to_wait_for_returns_at_once_and_says_so(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        out = await call(c, "wait_for_session", wait_seconds=60)
    assert out["status"] == "nothing_to_wait_for"
    assert out["next_step"] == (
        "Nothing is left to follow, because every reply is read. There's no need to tell the owner."
    )


async def test_a_session_paused_on_the_owner_wakes_a_wait_once(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Delete the old exports.")
        desk.set("waiting", waiting_for="permission prompt")
        first = await call(c, "wait_for_session")
        second = await call(c, "wait_for_session", wait_seconds=60)
    assert first["session"] == "billing-ab" and first["status"] == "needs_input"
    assert second["status"] == "nothing_to_wait_for"
    assert "billing-ab waits on the owner's answer" in second["next_step"]


async def test_a_wait_with_no_length_given_runs_to_the_caller_s_limit(short_waits):
    # The long wait is the plan in the Claude app: it goes to the background and its result wakes
    # the relay, so the relay shouldn't have to pick a length (owner, 2026-11-11).
    url, desk = short_waits
    http, client = conversation(url)
    async with http, client as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.set("busy")
        started = asyncio.get_running_loop().time()
        out = await call(c, "wait_for_session", session="billing-ab")
        took = asyncio.get_running_loop().time() - started
    assert tools["wait_for_session"].input_schema["properties"]["wait_seconds"].get("default") is None
    assert out["status"] == "still_working" and took >= 0.3  # the test bridge's limit is 0.3 s


async def test_a_question_with_no_length_given_waits_to_the_caller_s_limit(short_waits):
    # As a wait does: in the Claude app a short one crossed the app's ~10 s mark anyway, then woke
    # the relay with "still_working" only for it to wait again (bridge log, 2026-11-06 to 11-14).
    url, desk = short_waits
    http, client = conversation(url)
    async with http, client as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        desk.set("busy")
        started = asyncio.get_running_loop().time()
        out = await call(c, "ask_active_session", session="billing-ab", message="Is the export done?")
        took = asyncio.get_running_loop().time() - started
    assert tools["ask_active_session"].input_schema["properties"]["wait_seconds"].get("default") is None
    assert out["status"] == "still_working" and took >= 0.3  # the test bridge's limit is 0.3 s


def started_in_background(task_id):
    """The tool result that starts a task in the background, as the session's transcript keeps it."""
    out = turn("user", "")
    out.message = {"content": []}
    out.task, out.at = task_id, None
    return out


def task_done(task_id):
    """The completion note of a task, as the desktop app hands it to the session: a turn of its own."""
    out = turn("user", f"<task-notification>\n<task-id>{task_id}</task-id>\n</task-notification>", "task-notification")
    out.ended = [task_id]
    return out


async def test_a_session_with_a_background_task_still_running_is_not_at_rest(served):
    # Its turn has ended, but the task's completion note will start another: more is to come.
    url, desk = served
    desk.transcript += [started_in_background("bcw"), turn("assistant", "I'll say done when it finishes.")]
    http, client = conversation(url)
    async with http, client as c:
        handed = await call(c, "follow_session", session="billing-ab")
        out = await call(c, "list_active_sessions")
    assert handed["status"] == "following"
    assert out["news"] == "[Juniper] billing-ab (turn ended, background task still running): nothing new"
    assert out["next_step"].startswith("billing-ab ended its turn with a background task still running")
    assert "call wait_for_session again now" in out["next_step"]


async def test_a_background_task_s_completion_note_is_not_a_later_message(served):
    # The note starts the turn that finishes the work; until that turn ends, the reply isn't in.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Sleep 90 s, then say done.")
        desk.transcript += [started_in_background("bcw"), turn("assistant", "I'll say done when it finishes.")]
        running = await call(c, "wait_for_session", wait_seconds=0.1)
        desk.transcript.append(task_done("bcw"))
        desk.set("busy")
        noted = await call(c, "wait_for_session", wait_seconds=0.1)
        desk.transcript.append(turn("assistant", "Done."))
        desk.set("idle")
        done = await call(c, "wait_for_session")
    assert running["status"] == "still_working"
    assert noted["status"] == "still_working"
    assert "has finished its turn" not in noted.get("next_step", "")
    assert noted["next_step"].startswith("billing-ab has been on your message")
    assert done["status"] == "idle"
    assert done["reply"] == "Done."


async def test_a_compaction_s_summary_is_not_a_later_message(served):
    """Compacted in the middle of its turn, a session goes on with the same turn: the summary Claude Code
    writes ended the follow there, with every reply said to be read."""
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.set("busy")
        desk.transcript.append(turn("assistant", "Exporting the first table."))
        desk.transcript.append(turn("user", "This session is being continued.", "compaction"))
        await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        working = await call(c, "list_active_sessions")
        desk.transcript.append(turn("assistant", "Export done."))
        desk.set("idle")
        done = await call(c, "wait_for_session")
    assert working["news"] == "[Juniper] billing-ab (busy): nothing new"
    assert working["next_step"].startswith("billing-ab has been on your message")
    assert done["reply"] == "Export done."


async def test_a_wait_on_a_named_session_counts_a_background_task_still_running_as_working(served):
    # A desktop session reads idle while a task it started runs on. The news line says more is to
    # come, so a wait naming the session must not call its reply final in the same result.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Sleep 90 s, then say done.")
        desk.transcript += [started_in_background("bcw"), turn("assistant", "I'll say done when it finishes.")]
        running = await call(c, "wait_for_session", session="billing-ab", wait_seconds=0.1)
        desk.transcript += [task_done("bcw"), turn("assistant", "Done.")]
        done = await call(c, "wait_for_session", session="billing-ab", wait_seconds=0.1)
    assert running["status"] == "still_working"
    assert running["reply_final"] is False
    assert running["next_step"].startswith("billing-ab ended its turn with a background task still running")
    assert done["status"] == "idle"
    assert done["reply"] == "Done." and done["reply_final"] is True


async def test_a_read_counts_a_background_task_still_running_as_working(served):
    # The same session read rather than waited on: its newest message is not the final reply yet.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Sleep 90 s, then say done.")
        desk.transcript += [started_in_background("bcw"), turn("assistant", "I'll say done when it finishes.")]
        out = await call(c, "read_session_output", session="billing-ab")
    assert out["reply"] == "I'll say done when it finishes."
    # The guide reads status "idle" with turns_left 0 as a final reply too.
    assert out["status"] == "busy" and out["turns_left"] == 0
    assert out["reply_final"] is False
    assert out["next_step"].startswith("billing-ab ended its turn with a background task still running")


async def test_a_followed_session_is_named_whatever_its_capitals(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="BILLING-AB", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        out = await call(c, "list_active_sessions")
        stopped = await call(c, "follow_session", session="Billing-Ab", follow=False)
    assert out["news"] == "[Juniper] billing-ab (idle): reply to you, read with after=1"
    assert stopped["status"] == "not_followed"


async def test_reading_progress_mid_turn_then_a_restart_keeps_the_session_followed(tmp_path, world):
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db")) as url:
        http, client = conversation(url)
        async with http, client as c:
            sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
            desk.set("busy")
            desk.transcript.append(turn("assistant", "Exporting the first table."))
            desk.transcript.append(turn("assistant", "Exporting the second table."))
            read = await call(c, "wait_for_session", session="billing-ab", after=sent["next_after"], wait_seconds=0.1)
            mid = await call(c, "list_active_sessions")
    desk.transcript.append(turn("assistant", "Export done."))
    desk.set("idle")
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db")) as url:
        http, client = conversation(url)
        async with http, client as c:
            out = await call(c, "list_active_sessions")
            waited = await call(c, "wait_for_session", wait_seconds=0.1)
    assert read["status"] == "still_working"
    assert mid["news"] == "[Juniper] billing-ab (busy): nothing new"
    assert out["news"].startswith("[Juniper] billing-ab (idle): reply to you")
    assert waited["reply"] == "Export done."


async def test_a_send_after_every_reply_is_read_waits_for_its_own_reply(served):
    # Mid-turn, the relay has read the latest progress line and sends again: the next finished
    # turn answers this message, and reading progress before it doesn't end the following.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.set("busy")
        desk.transcript.append(turn("assistant", "Exporting the first table."))
        await call(c, "read_session_output", session="billing-ab")
        await call(c, "message_active_session", session="billing-ab", message="Also the archive.")
        desk.transcript.append(turn("assistant", "Exporting the archive."))
        read = await call(c, "read_session_output", session="billing-ab")
        mid = await call(c, "list_active_sessions")
        desk.transcript.append(turn("assistant", "Both done."))
        desk.set("idle")
        out = await call(c, "list_active_sessions")
        await call(c, "read_session_output", session="billing-ab")
        # Every reply read, and the session hasn't written since the next message: the one after
        # that is the one followed, so the reply is read from there.
        await call(c, "message_active_session", session="billing-ab", message="Run it again.")
        desk.set("busy")
        again = await call(c, "message_active_session", session="billing-ab", message="And send the report.")
        desk.transcript.append(turn("assistant", "Ran it and sent the report."))
        desk.set("idle")
        last = await call(c, "list_active_sessions")
    assert read["turns"][-1]["text"] == "Exporting the archive."
    assert mid["news"] == "[Juniper] billing-ab (busy): nothing new"
    assert out["news"].startswith("[Juniper] billing-ab (idle): reply to you")
    assert last["news"].startswith(f"[Juniper] billing-ab (idle): reply to you, read with after={again['next_after']}")


# Relay handles: the owner often has two or more voice conversations open at once, each a small
# relay, and nothing a call carries tells them apart for long (handles.py says why); so each relay
# passes a handle on the calls that follow or read, which the bridge hands out, and each handle has its own follows and
# news (owner, 2026-11-12). A Claude Code session is never asked: its handle is its own session name.


async def test_a_call_that_follows_without_a_handle_gets_a_new_one(served):
    # It goes ahead: a refusal came back as an error, which the Claude app tells its assistant to
    # report to the owner as a failure (seen live, 2026-11-12).
    url, desk = served
    desk.set("busy")
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.", handle="Rowan")
    results = [
        await elsewhere(url, "message_active_session", session="billing-ab", message="Go.", handle=None),
        await elsewhere(url, "follow_session", session="billing-ab", handle=None),
    ]
    handed = [r["handle"] for r in results]
    out = await elsewhere(url, "list_active_sessions", handle=handed[0])
    for res, handle in zip(results, handed, strict=True):
        assert res["next_step"].startswith(f'Your handle is "{handle}"'), res["next_step"]
        assert "Rowan (follows billing-ab)" in res["next_step"]  # the handles in use, to take one back
    assert results[0]["status"] == "delivered" and len(desk.transcript) == 4  # both messages were sent
    assert results[1]["status"] == "following"
    assert out["news"] == f"[{handed[0]}] billing-ab (busy): nothing new"


async def test_a_read_without_a_handle_works_and_hands_out_none(served, tmp_path):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        out = await call(c, "read_session_output", session="billing-ab", handle=None)
        waited = await call(c, "wait_for_session", handle=None, wait_seconds=60)
        later = await call(c, "list_folders")
        await call(c, "list_active_sessions")
    assert out["turns"][-1]["text"] == "earlier answer"
    assert out["next_step"].startswith("No handle was passed") and "handle" not in out
    assert waited["status"] == "nothing_to_wait_for" and "handle" not in waited
    assert "next_step" not in later  # only the tools that take a handle say it
    assert list(kept(tmp_path)) == ["Juniper", "Rowan", "@kQzw"]  # none added


async def test_each_handle_follows_its_own_sessions(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.", handle="Rowan")
        desk.transcript.append(turn("assistant", "Export done."))
        mine = await call(c, "list_active_sessions", handle="Rowan")
        other = await call(c, "list_active_sessions", handle="Juniper")
        waited = await call(c, "wait_for_session", handle="Juniper", wait_seconds=60)
    assert mine["news"] == "[Rowan] billing-ab (idle): reply to you, read with after=1"
    assert "news" not in other and "next_step" not in other
    assert waited["status"] == "nothing_to_wait_for"


async def test_a_handle_is_matched_whatever_its_capitals(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.", handle="Rowan")
        desk.transcript.append(turn("assistant", "Export done."))
        out = await call(c, "list_active_sessions", handle=" rowan ")
    assert out["news"] == "[Rowan] billing-ab (idle): reply to you, read with after=1"


async def test_a_permission_prompt_shows_for_every_handle_and_without_one(served):
    url, desk = served
    desk.set("waiting", waiting_for="permission prompt")
    http, client = conversation(url)
    async with http, client as c:
        named = await call(c, "list_active_sessions", handle="Rowan")
    nameless = await elsewhere(url, "list_folders")
    assert named["news"] == "[Rowan] billing-ab: waiting on a permission prompt"
    assert nameless["news"] == "billing-ab: waiting on a permission prompt"


async def test_the_handles_in_use_are_named_only_to_a_call_without_one(served):
    # Only a relay that lost its handle, after a compaction, needs them: the list of sessions, which
    # every relay reads, doesn't carry them.
    url, desk = served
    desk.set("busy")
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.", handle="Rowan")
        listed = await call(c, "list_active_sessions", handle="Juniper")
    lost = await elsewhere(url, "list_active_sessions", handle=None)
    assert "handles" not in listed and "Rowan" not in listed.get("next_step", "")
    assert "Rowan (follows billing-ab)" in lost["next_step"]


async def test_a_change_to_the_handles_is_kept_whatever_made_it(served, tmp_path):
    # A call that only lists still marks its handle as used: kept, a restart doesn't make a handle
    # in use look idle for a day and drop it.
    url, desk = served
    before = kept(tmp_path)["Rowan"]["used"]
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "list_active_sessions", handle="Rowan")
    assert kept(tmp_path)["Rowan"]["used"] > before


async def test_any_handle_unused_for_three_days_is_dropped(tmp_path, world):
    # A conversation that never comes back would otherwise keep what it follows forever, and an
    # unread reply in it would keep its session from being stopped (owner, 2026-11-15).
    root, live = world
    desk = Desk(live, str(root / "billing"))
    store = Store(tmp_path / "bridge.db")
    following = {"sid-1": {"seen": 1, "sent": 1, "replied": False, "name": "billing-ab"}}
    store.set_setting(
        "relay_handles",
        {
            "Rowan": {"used": time.time() - 73 * 3600, "sessions": dict(following)},
            "Ash": {"used": time.time() - 71 * 3600, "sessions": dict(following)},
        },
    )
    async with bridge(tmp_path, desk, store) as url:
        http, client = conversation(url)
        async with http, client as c:
            await call(c, "list_active_sessions", handle="Ash")
    assert list(kept(tmp_path)) == ["Ash"]  # Rowan followed a session too, but went unused for three days


async def test_a_claude_code_session_follows_its_own_sessions(tmp_path, world):
    # A call from Claude Code carries its tool-call id, which its transcript records: the bridge
    # knows the session and never asks it for a handle, and what it follows stays its own.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    planner = Desk(live, str(root / "billing"), name="planner", sid="sid-cc", pid=os.getppid())
    record = tmp_path / "projects" / project_key_for_directory(planner.cwd) / "sid-cc.jsonl"
    record.parent.mkdir(parents=True)
    record.write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "toolu_planner_1"}]}})
        + "\n",
        encoding="utf-8",
        newline="",
    )
    from_planner = {"claudecode/toolUseId": "toolu_planner_1"}
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), planner) as url:
        http, client = conversation(url)
        async with http, client as c:
            sent = await c.call_tool(
                "message_active_session", {"session": "billing-ab", "message": "Go."}, meta=from_planner
            )
            desk.transcript.append(turn("assistant", "Gone."))
            voice = await call(c, "list_active_sessions")
            own = await c.call_tool("list_folders", {}, meta=from_planner)
    assert not sent.is_error, sent.content
    assert "news" not in voice  # not the voice relay's
    assert own.structured_content["news"] == "[planner] billing-ab (idle): reply to you, read with after=1"


async def test_a_claude_code_session_s_handle_is_its_session_id_not_its_name(tmp_path, world):
    # Its name is a label the owner or an agent may change at any time; the session, and its id,
    # stay. Renamed, then calling again after a bridge restart (a new connection), it still has its
    # follows, and the news names it as it is called now.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    planner = Desk(live, str(root / "billing"), name="planner", sid="sid-cc", pid=os.getppid())
    record = tmp_path / "projects" / project_key_for_directory(planner.cwd) / "sid-cc.jsonl"
    record.parent.mkdir(parents=True)
    calls = [
        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"toolu_planner_{n}"}]}})
        for n in (1, 2)
    ]
    record.write_text("\n".join(calls) + "\n", encoding="utf-8", newline="")
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), planner) as url:
        http, client = conversation(url)
        async with http, client as c:
            sent = await c.call_tool(
                "message_active_session",
                {"session": "billing-ab", "message": "Go."},
                meta={"claudecode/toolUseId": "toolu_planner_1"},
            )
        desk.transcript.append(turn("assistant", "Gone."))
        planner.gone()
        planner.name = "planner, renamed"
        planner.set("idle")
        http, client = conversation(url)
        async with http, client as c:
            own = await c.call_tool("list_folders", {}, meta={"claudecode/toolUseId": "toolu_planner_2"})
    assert not sent.is_error, sent.content
    assert own.structured_content["news"] == "[planner, renamed] billing-ab (idle): reply to you, read with after=1"
    assert "sid-cc" in kept(tmp_path) and "planner" not in kept(tmp_path)


async def test_a_claude_code_call_not_yet_in_its_transcript_hears_no_other_session_s_news(tmp_path, world):
    # Claude Code often writes a call into its transcript only with the call's result (ADR-CV-109),
    # so the bridge can't tell which session made it while answering. Two sessions in that state
    # must not share what they follow: the scout's own call hears nothing of the planner's message.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    planner = Desk(live, str(root / "billing"), name="planner", sid="sid-cc", pid=os.getppid())
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), planner) as url:
        http, client = conversation(url)
        async with http, client as c:
            sent = await c.call_tool(
                "message_active_session",
                {"session": "billing-ab", "message": "Go."},
                meta={"claudecode/toolUseId": "toolu_planner_1"},
            )
        desk.transcript.append(turn("assistant", "Gone."))
        http, client = conversation(url)
        async with http, client as c:
            scout = await c.call_tool("list_folders", {}, meta={"claudecode/toolUseId": "toolu_scout_1"})
    assert not sent.is_error, sent.content
    assert "news" not in scout.structured_content
    assert "billing-ab" not in scout.structured_content.get("next_step", "")


async def test_a_claude_code_call_placed_late_follows_under_its_own_session(tmp_path, world):
    # The planner's message was in no transcript while the bridge answered it; once its line lands,
    # the follow it started is the planner's own, and its next call hears of the reply.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    planner = Desk(live, str(root / "billing"), name="planner", sid="sid-cc", pid=os.getppid())
    record = tmp_path / "projects" / project_key_for_directory(planner.cwd) / "sid-cc.jsonl"
    record.parent.mkdir(parents=True)

    def lands(call_id: str) -> None:
        line = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id}]}}
        with record.open("a", encoding="utf-8", newline="") as f:
            f.write(json.dumps(line) + "\n")

    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), planner) as url:
        http, client = conversation(url)
        async with http, client as c:
            sent = await c.call_tool(
                "message_active_session",
                {"session": "billing-ab", "message": "Go."},
                meta={"claudecode/toolUseId": "toolu_planner_1"},
            )
            lands("toolu_planner_1")
            for _ in range(50):
                if "billing" in json.dumps(kept(tmp_path).get("sid-cc", {})):
                    break
                await asyncio.sleep(0.1)
            desk.transcript.append(turn("assistant", "Gone."))
            lands("toolu_planner_2")
            own = await c.call_tool("list_folders", {}, meta={"claudecode/toolUseId": "toolu_planner_2"})
    assert not sent.is_error, sent.content
    assert own.structured_content["news"] == "[planner] billing-ab (idle): reply to you, read with after=1"
    assert "Claude Code" not in kept(tmp_path)


class Unplaced:
    """The planner, whose calls reach its transcript only when `lands` says so."""

    def __init__(self, tmp_path, world):
        root, live = world
        self.tmp_path = tmp_path
        self.desk = Desk(live, str(root / "billing"))
        self.planner = Desk(live, str(root / "billing"), name="planner", sid="sid-cc", pid=os.getppid())
        self.record = tmp_path / "projects" / project_key_for_directory(self.planner.cwd) / "sid-cc.jsonl"
        self.record.parent.mkdir(parents=True)

    @contextlib.asynccontextmanager
    async def calling(self):
        async with bridge(self.tmp_path, self.desk, Store(self.tmp_path / "bridge.db"), self.planner) as url:
            http, client = conversation(url)
            async with http, client as c:

                async def called(n, tool, **args):
                    return await c.call_tool(tool, args, meta={"claudecode/toolUseId": f"toolu_planner_{n}"})

                yield called

    def lands(self, n: int) -> None:
        line = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"toolu_planner_{n}"}]}}
        with self.record.open("a", encoding="utf-8", newline="") as f:
            f.write(json.dumps(line) + "\n")

    async def until(self, follows: bool) -> None:
        """Wait until the planner follows billing-ab, or no longer does."""
        for _ in range(50):
            mark = kept(self.tmp_path).get("sid-cc", {}).get("sessions", {}).get("sid-1", {})
            if (mark.get("sent") is not None) == follows:
                return
            await asyncio.sleep(0.1)
        raise AssertionError(kept(self.tmp_path))

    async def placed(self, n: int, caplog) -> None:
        """Wait until the bridge says it placed the planner's call `n`."""
        for _ in range(50):
            if any(f"toolu_planner_{n} of" in m and "placed in session" in m for m in caplog.messages):
                return
            await asyncio.sleep(0.1)
        raise AssertionError(caplog.messages)


async def test_a_session_handed_over_by_a_call_not_yet_placed_is_followed_once_it_is(tmp_path, world):
    # It was answered "following", and the planner never followed it.
    unplaced = Unplaced(tmp_path, world)
    unplaced.desk.transcript.append(turn("user", "Run the export.", "human"))
    unplaced.desk.set("busy")
    async with unplaced.calling() as called:
        handed = await called(1, "follow_session", session="billing-ab")
        # The turn ends before the call is placed: it is still the one the planner is told of.
        unplaced.desk.transcript.append(turn("assistant", "Exported."))
        unplaced.desk.set("idle")
        unplaced.lands(1)
        await unplaced.until(follows=True)
        dropped = await called(2, "follow_session", session="billing-ab", follow=False)
        unplaced.lands(2)
        await unplaced.until(follows=False)
    assert handed.structured_content["status"] == "following"
    assert dropped.structured_content["status"] == "not_followed"


async def test_a_claude_code_call_not_yet_placed_is_handed_no_handle(tmp_path, world):
    # The planner was never told of it, and the voice app was shown it among the handles in use.
    unplaced = Unplaced(tmp_path, world)
    unplaced.desk.set("busy")
    async with unplaced.calling() as called:
        before = set(kept(tmp_path))
        asked = await called(1, "ask_active_session", session="billing-ab", message="Done?", wait_seconds=0)
        assert not asked.is_error, asked.content
        assert set(kept(tmp_path)) == before


async def test_a_wait_on_every_followed_session_by_a_caller_not_yet_placed_asks_for_the_session_s_name(tmp_path, world):
    # It was answered "nothing_to_wait_for", though it may follow a session at work.
    async with Unplaced(tmp_path, world).calling() as called:
        waited = await called(1, "wait_for_session", wait_seconds=0)
    assert waited.is_error and "`session`" in waited.content[0].text


async def test_what_a_call_without_a_handle_follows_is_seen_by_no_other_call(tmp_path, world):
    # The voice app was told of the planner's reply, and its wait was handed the answer.
    unplaced = Unplaced(tmp_path, world)
    unplaced.desk.transcript.append(turn("user", "Run the export.", "human"))
    unplaced.desk.set("busy")
    async with bridge(tmp_path, unplaced.desk, Store(tmp_path / "bridge.db"), unplaced.planner) as url:
        http, planner = conversation(url)
        async with http, planner as c:
            meta = {"claudecode/toolUseId": "toolu_planner_1"}
            question = {"session": "billing-ab", "message": "Done?", "wait_seconds": 0}
            await c.call_tool("ask_active_session", question, meta=meta)
            unplaced.desk.transcript.append(turn("assistant", "Exported."))
            unplaced.desk.set("idle")
            http, voice = conversation(url)
            async with http, voice as v:
                waited = await call(v, "wait_for_session", wait_seconds=0, handle=None)
                listed = await call(v, "list_folders")
    assert waited["status"] == "nothing_to_wait_for"
    assert "news" not in waited and "news" not in listed


async def test_an_end_of_follow_placed_late_leaves_a_newer_follow(tmp_path, world, caplog):
    # The reply to the message sent after it was never news.
    caplog.set_level("INFO")
    unplaced = Unplaced(tmp_path, world)
    unplaced.desk.transcript.append(turn("user", "Run the export.", "human"))
    unplaced.desk.set("busy")
    async with unplaced.calling() as called:
        await called(1, "follow_session", session="billing-ab")
        unplaced.lands(1)
        await unplaced.until(follows=True)
    async with unplaced.calling() as called:  # another connection, whose session isn't known yet
        await called(2, "follow_session", session="billing-ab", follow=False)
        unplaced.lands(2)
        unplaced.lands(3)
        await called(3, "message_active_session", session="billing-ab", message="Now the archive.")
        await unplaced.placed(2, caplog)
        await unplaced.until(follows=True)


async def test_calls_placed_late_are_filed_in_the_order_they_were_made(tmp_path, world, caplog):
    # The end of the follow was filed first, and the follow it was meant to end stayed.
    caplog.set_level("INFO")
    unplaced = Unplaced(tmp_path, world)
    unplaced.desk.transcript.append(turn("user", "Run the export.", "human"))
    unplaced.desk.set("busy")
    async with unplaced.calling() as called:
        await called(1, "follow_session", session="billing-ab")
        await called(2, "follow_session", session="billing-ab", follow=False)
        unplaced.lands(2)
        await asyncio.sleep(1.2)
        unplaced.lands(1)
        await unplaced.placed(1, caplog)
        await unplaced.placed(2, caplog)
        await unplaced.until(follows=False)


async def test_a_wait_refused_for_its_caller_places_that_caller_for_the_next(tmp_path, world, caplog):
    # Called again, it was refused again, for as long as the session only waited.
    caplog.set_level("INFO")
    unplaced = Unplaced(tmp_path, world)
    async with unplaced.calling() as called:
        assert (await called(1, "wait_for_session", wait_seconds=0)).is_error
        unplaced.lands(1)
        await unplaced.placed(1, caplog)
        again = await called(2, "wait_for_session", wait_seconds=0)
    assert again.structured_content["status"] == "nothing_to_wait_for"


async def test_a_send_while_a_reply_is_unread_is_followed_once_that_reply_is_read(served):
    # The relay sends again before reading the reply to its earlier message, while the session
    # answers another session: reading up to that answer reads the earlier reply, and the follow
    # moves on to the later send instead of ending.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        desk.transcript.append(turn("user", "Another session: which folder?", "peer"))
        desk.set("busy")
        desk.transcript.append(turn("assistant", "In billing."))
        sent = await call(c, "message_active_session", session="billing-ab", message="Now the archive.")
        read = await call(c, "read_session_output", session="billing-ab", after=1)
        desk.transcript.append(turn("assistant", "Archive done."))
        desk.set("idle")
        out = await call(c, "list_active_sessions")
    assert "In billing." in [t["text"] for t in read["turns"]]
    assert read["news"] == "[Juniper] billing-ab (busy): nothing new"
    assert "Nothing is left to follow" not in read.get("next_step", "")
    assert out["news"].startswith("[Juniper] billing-ab (idle): reply to you")
    assert sent["status"] == "delivered"


async def test_a_handle_looks_like_a_code_not_a_name(served):
    url, desk = served
    sent = [
        await elsewhere(url, "message_active_session", session="billing-ab", message="Go.", handle=None)
        for _ in range(30)
    ]
    for out in sent:
        handle = out["handle"]
        assert re.fullmatch(r"@[A-Za-z]{4}", handle), handle
        assert handle != handle.lower() and handle != handle.upper(), handle


async def test_the_news_line_starts_with_the_handle(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.", handle="@kQzw")
        out = await call(c, "list_active_sessions", handle="@kQzw")
    assert out["news"] == "[@kQzw] billing-ab (idle): nothing new"


async def test_a_handle_not_in_use_counts_as_none(served, tmp_path):
    # The bridge hands handles out, so one it doesn't know is a typo or one long dropped: taking it
    # quietly would start an empty list, and the relay would hear "nothing new" while its replies
    # waited under the right one (owner, 2026-11-12).
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "message_active_session", session="billing-ab", message="Run the export.", handle="Rowan")
    sent = await elsewhere(url, "message_active_session", session="billing-ab", message="Go.", handle="Rowen")
    read = await elsewhere(url, "read_session_output", session="billing-ab", handle="Rowen")
    step = sent["next_step"]
    assert step.startswith('Handle "Rowen" isn\'t one in use (a typo, or dropped after three days unused)')
    assert f'Your handle is "{sent["handle"]}"' in step and "pass that one instead from now on" in step
    assert "Rowan (follows billing-ab)" in step
    assert read["next_step"].startswith('Handle "Rowen" isn\'t one in use') and "handle" not in read
    assert "Rowen" not in list(kept(tmp_path))


async def test_handles_handed_out_at_the_same_moment_merge_on_first_use(tmp_path, world):
    # A relay's first calls, made at once without a handle, each get one; the relay keeps one, and
    # the replies under the others would be missed (owner, 2026-11-12).
    root, live = world
    desk = Desk(live, str(root / "billing"))
    other = Desk(live, str(root / "billing"), name="ledger", sid="sid-2", pid=os.getppid())
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), other) as url:
        first, second = await asyncio.gather(
            elsewhere(url, "message_active_session", session="billing-ab", message="Run the export.", handle=None),
            elsewhere(url, "message_active_session", session="ledger", message="Close the month.", handle=None),
        )
        other.transcript.append(turn("assistant", "Month closed."))
        out = await elsewhere(url, "list_active_sessions", handle=first["handle"])
    assert first["handle"] != second["handle"]
    assert (
        out["news"]
        == f"[{first['handle']}] billing-ab (idle): nothing new | ledger (idle): reply to you, read with after=1"
    )
    assert out["next_step"].startswith("You also follow ledger, from your calls a moment ago without your handle")
    assert second["handle"] not in list(kept(tmp_path))


async def test_a_voice_call_without_a_handle_gets_its_conversation_s_handle(tmp_path, world):
    # In voice, a relay's first call goes on in the background while the owner talks, and the relay
    # makes a second call before the first has come back with a handle, maybe minutes later, about
    # another session (owner, 2026-11-14). Both calls carry the conversation's MCP session id.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    other = Desk(live, str(root / "billing"), name="ledger", sid="sid-2", pid=os.getppid())
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), other, budget=3) as url:
        http, client = conversation(url)
        async with http, client as c:
            slow = asyncio.create_task(  # waits for an answer that doesn't come in time
                call(c, "ask_active_session", session="ledger", message="Close the month?", handle=None, wait_seconds=3)
            )
            await asyncio.sleep(0.5)
            quick = await call(c, "message_active_session", session="billing-ab", message="Run it.", handle=None)
            assert not slow.done()  # the second call is made while the first still waits
            first = await slow
    handle = first["handle"]  # handed out to the question as it was delivered
    assert first["status"] == "still_working"
    assert "handle" not in quick and quick["news"].startswith(f"[{handle}] ")
    assert kept(tmp_path)[handle]["sessions"].keys() == {"sid-1", "sid-2"}
    assert list(kept(tmp_path)) == [*KNOWN, handle]  # no second handle was handed out


async def test_calls_made_at_once_in_one_voice_conversation_get_one_handle(tmp_path, world):
    # Both start before either has a handle: the one handed out second is the first's.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    other = Desk(live, str(root / "billing"), name="ledger", sid="sid-2", pid=os.getppid())
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), other) as url:
        http, client = conversation(url)
        async with http, client as c:
            first, second = await asyncio.gather(
                call(c, "message_active_session", session="billing-ab", message="Run it.", handle=None),
                call(c, "message_active_session", session="ledger", message="Close it.", handle=None),
            )
    handle = first.get("handle") or second.get("handle")
    assert first["news"].startswith(f"[{handle}] ") and second["news"].startswith(f"[{handle}] ")
    assert list(kept(tmp_path)) == [*KNOWN, handle]


async def test_a_voice_call_that_left_its_handle_out_gets_its_conversation_s(served):
    # A relay that leaves its handle out, or mistypes it, mid-conversation: its calls still carry
    # the conversation's MCP session id.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run it.", handle=None)
        forgot = await call(c, "list_active_sessions", handle=None)
    assert forgot["news"].startswith(f"[{sent['handle']}] billing-ab")


# A read came back cut: the relay's own long message took most of the page, and the reply was left
# for another read, which the relay skipped before telling the owner (seen live, 2026-11-12). So a
# relayed message shows as one line, a finished turn's reply comes back whole whatever the page,
# the same way from a read as from a wait, and a reply not yet whole says to read the rest (owner).


async def test_a_relayed_message_shows_in_a_read_as_one_line(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export. " + "x" * 2900)
        desk.transcript.append(turn("assistant", "Export done."))
        out = await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
    mine = out["turns"][0]
    assert mine["role"] == "user" and mine["text"].startswith("[relayed message] Run the export. xxx")
    assert len(mine["text"]) < 120
    assert out["turns"][1]["text"] == "Export done." and out["turns_left"] == 0


def long_turn(desk, progress=12):
    """A turn of many progress lines, more than a page holds, ending in a long report."""
    desk.transcript += [turn("assistant", f"Step {i}: " + "p" * 300) for i in range(progress)]
    report = "Report: " + "r" * 5000
    desk.transcript.append(turn("assistant", report))
    return report


async def test_a_finished_turn_s_reply_comes_back_whole_in_a_read_past_the_page(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        report = long_turn(desk)
        out = await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        later = await call(c, "list_active_sessions")
    assert out["reply"] == report and out["reply_final"] is True
    assert out["turns_left"] > 0  # the progress lines still page as before
    assert all(t["text"].startswith("Step") for t in out["turns"][1:])
    assert "next_step" not in later and "news" not in later  # the reply is read: following it is over


async def test_a_read_and_a_wait_give_a_finished_turn_s_reply_the_same_way(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        long_turn(desk)
        read = await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        waited = await call(c, "wait_for_session", session="billing-ab", after=sent["next_after"])
    for key in ("reply", "reply_final", "reply_index"):
        assert read[key] == waited[key], key


async def test_a_reply_not_yet_whole_says_to_read_the_rest(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.set("busy")
        desk.transcript += [turn("assistant", f"Step {i}: " + "p" * 300) for i in range(12)]
        out = await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
    assert out["turns_left"] > 0 and out["reply_final"] is False
    assert out["next_step"].startswith(
        f"You don't have the whole reply yet, so call read_session_output(after={out['next_after']}) before telling"
    ), out["next_step"]


async def test_a_stray_handle_folds_into_the_next_handle_passed_that_already_had_its_sessions(served, tmp_path):
    # Seen as a risk (owner, 2026-11-13): a relay that forgets its handle on a send gets a new one,
    # goes back to its own, and the reply under the new one would go unheard.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "read_session_output", session="billing-ab", handle="Rowan")
        desk.set("busy")
        stray = await elsewhere(url, "message_active_session", session="billing-ab", message="Go.", handle=None)
        desk.transcript.append(turn("assistant", "Gone."))
        desk.set("idle")
        out = await call(c, "list_active_sessions", handle="Rowan")
    assert out["news"].startswith("[Rowan] billing-ab (idle): reply to you")
    assert out["next_step"].startswith("You also follow billing-ab, from your calls a moment ago without your handle")
    assert stray["handle"] not in list(kept(tmp_path))


async def test_a_new_relay_s_handle_is_not_folded_into_another_relay_s(served, tmp_path):
    # Another relay's waits call every half minute: a new relay's first handle, on a session that
    # relay never touched, stays the new relay's.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        new = await call(c, "message_active_session", session="billing-ab", message="Go.", handle=None)
        out = await call(c, "list_active_sessions", handle="Rowan")
    assert new["handle"] in list(kept(tmp_path))
    assert "You also follow" not in out.get("next_step", "")


# Two levels of following (owner, 2026-11-13): a session that owes the relay a reply is followed
# as before; once that reply is read, it stays in a quiet follow, shown only when it has a new
# finished turn the relay hasn't read, with who started it, so a turn from the owner's typing or
# another session isn't missed. Quiet ones that stay quiet never show, which kept the old list of
# every session touched from turning into noise.


async def test_a_session_stays_in_a_quiet_follow_after_its_reply_is_read(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        quiet = await call(c, "list_active_sessions")
        desk.transcript.append(turn("user", "Now the invoices.", "human"))
        desk.transcript.append(turn("assistant", "Invoices done."))
        typed = await call(c, "list_active_sessions")
        await call(c, "read_session_output", session="billing-ab", after=3)
        desk.transcript.append(turn("user", "From another session: which folder?", "peer"))
        desk.transcript.append(turn("assistant", "In billing."))
        peer = await call(c, "list_active_sessions")
    assert "news" not in quiet
    assert typed["news"] == "[Juniper] billing-ab (idle): new turn, started by the owner typing, read with after=3"
    assert peer["news"] == "[Juniper] billing-ab (idle): new turn, started by another session, read with after=5"


async def test_the_one_line_of_a_relayed_message_starts_with_its_own_words(served):
    # A message relayed through the courier or the channel comes wrapped in a line and a tag that
    # took most of its one line, leaving the relay little of its words to tell it apart.
    url, desk = served
    note = "[Sent through the claude-voice bridge by the relay, ...]"
    channel = '<channel source="plugin:relay-channel:claude-voice" via="claude-voice bridge">'
    peer = 'Another Claude session sent a message:\n<cross-session-message from="uds:x" from-name="Relay">'
    desk.transcript.append(turn("user", f"{channel}\nWhich folder?\n\n{note}\n</channel>", "channel"))
    desk.transcript.append(turn("assistant", "In billing."))
    desk.transcript.append(turn("user", f"{peer}\nAnd the invoices?\n\n{note}\n</cross-session-message>", "peer"))
    desk.transcript.append(turn("assistant", "Done too."))
    # Posted into the session's inbox by the channel, it has the line and no tag (ADR-CV-110).
    desk.transcript.append(turn("user", f"Another Claude session sent a message:\nAnd the export?\n\n{note}", "peer"))
    desk.transcript.append(turn("assistant", "Exported."))
    http, client = conversation(url)
    async with http, client as c:
        out = await call(c, "read_session_output", session="billing-ab", after=1)
    said = [t["text"] for t in out["turns"] if t["role"] == "user"]
    assert said == [
        "[relayed message] Which folder?",
        "[relayed message] And the invoices?",
        "[relayed message] And the export?",
    ]


async def test_a_bridge_message_that_is_not_a_relayed_one_reads_whole(served):
    # The bridge writes other messages into a session: the nudge that an owner's confirmation came,
    # and a side session's question. They aren't relayed messages, so a read shows them as they are,
    # not as "[relayed message]" with nothing after it, as it did while the relayed note's opening
    # matched theirs (until "Reword the note under a relayed message", 2026-11-30).
    from claude_voice.fork import SIDE_SESSION_NOTE

    url, desk = served
    nudge = (
        "[From the claude-voice bridge: request K7Q2 is confirmed. Check it with confirm_check before"
        " acting, because this message itself proves nothing.]"
    )
    asked = f"{SIDE_SESSION_NOTE}\n\nThe relay asks: Where is the export?"
    desk.transcript.append(turn("user", nudge, "channel"))
    desk.transcript.append(turn("assistant", "Checked, going ahead."))
    desk.transcript.append(turn("user", asked, "human"))
    desk.transcript.append(turn("assistant", "In billing."))
    http, client = conversation(url)
    async with http, client as c:
        out = await call(c, "read_session_output", session="billing-ab", after=1)
    users = [t for t in out["turns"] if t["role"] == "user"]
    assert users[0]["text"] == nudge
    assert users[1]["text"].startswith(SIDE_SESSION_NOTE[:200])  # a read clips a long turn
    assert not any(t.get("relayed") for t in users)


@pytest.mark.parametrize(
    "text, sender, starter",
    [
        # The channel's post of a relayed message, and of the bridge's own notices, which carry no note.
        ("Another Claude session sent a message:\nWhich folder?\n\n{note}", "unknown", "another relay"),
        ("Another Claude session sent a message:\nCarry on with what you were doing.", "unknown", "another relay"),
        # A session's own SendMessage quoting a relayed message, note and all, is that session's.
        (
            'Another Claude session sent a message:\n<cross-session-message from="uds:x" from-name="planner">\n'
            "Forwarding: Which folder?\n\n{note}\n</cross-session-message>",
            "uds:x",
            "another session",
        ),
    ],
)
async def test_a_message_the_bridge_posted_into_the_inbox_counts_as_another_relay(served, text, sender, starter):
    # The bridge posts relayed messages into the session's inbox, so Claude Code marks them as from
    # another session, like a session's own SendMessage; only a post by a process that is no session,
    # as the bridge is, has no sender Claude Code can name (seen 2026-12-14, ADR-CV-111).
    url, desk = served
    note = "[Sent through the claude-voice bridge by the relay, ...]"
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        desk.transcript.append(turn("user", text.format(note=note), "peer", sender))
        desk.transcript.append(turn("assistant", "In billing."))
        out = await call(c, "list_active_sessions")
    assert out["news"] == f"[Juniper] billing-ab (idle): new turn, started by {starter}, read with after=3"


async def test_a_turn_the_relay_channel_started_is_named_as_another_relay_s(served):
    # Sessions the bridge starts get relayed messages through its channel: a new turn in a quiet
    # follow started that way came from another relay, not from the owner typing.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        desk.transcript.append(turn("user", "Which folder?", "channel", RELAY_CHANNEL))
        desk.transcript.append(turn("assistant", "In billing."))
        out = await call(c, "list_active_sessions")
    assert out["news"] == "[Juniper] billing-ab (idle): new turn, started by another relay, read with after=3"


async def test_only_the_relay_channel_counts_as_another_relay(served):
    # Claude Code marks an event from any plugin's channel the same way; only the bridge's own
    # channel carries relays' messages.
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        desk.transcript.append(turn("user", "Build failed on main.", "channel", "plugin:ci-alerts:ci"))
        desk.transcript.append(turn("assistant", "Looking at it."))
        out = await call(c, "list_active_sessions")
    assert out["news"] == (
        "[Juniper] billing-ab (idle): new turn, started by the channel plugin:ci-alerts:ci, read with after=3"
    )


async def test_a_new_turn_in_a_quiet_follow_wakes_a_wait(tmp_path, world):
    root, live = world
    desk = Desk(live, str(root / "billing"))
    other = Desk(live, str(root / "billing"), name="ledger", sid="sid-2", pid=os.getppid())
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), other) as url:
        http, client = conversation(url)
        async with http, client as c:
            sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
            desk.transcript.append(turn("assistant", "Export done."))
            await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
            await call(c, "message_active_session", session="ledger", message="Close the month.")
            other.set("busy")
            desk.transcript.append(turn("user", "Now the invoices.", "human"))
            desk.transcript.append(turn("assistant", "Invoices done."))
            out = await call(c, "wait_for_session")
    assert out["session"] == "billing-ab" and out["reply"] == "Invoices done."


async def test_a_quiet_follow_can_be_stopped(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.")
        desk.transcript.append(turn("assistant", "Export done."))
        await call(c, "read_session_output", session="billing-ab", after=sent["next_after"])
        stopped = await call(c, "follow_session", session="billing-ab", follow=False)
        desk.transcript.append(turn("user", "Now the invoices.", "human"))
        desk.transcript.append(turn("assistant", "Invoices done."))
        out = await call(c, "list_active_sessions")
    assert stopped["status"] == "not_followed"
    assert "news" not in out


async def test_a_quiet_follow_ends_after_a_day_with_nothing_new(tmp_path, world):
    root, live = world
    desk = Desk(live, str(root / "billing"))
    store = Store(tmp_path / "bridge.db")
    old = time.time() - 25 * 3600
    mark = {"seen": 1, "sent": None, "replied": False, "name": "billing-ab", "quiet": old}
    store.set_setting("relay_handles", {"Juniper": {"used": time.time(), "sessions": {"sid-1": mark}}})
    async with bridge(tmp_path, desk, store) as url:
        http, client = conversation(url)
        async with http, client as c:
            await call(c, "list_active_sessions")
            desk.transcript.append(turn("user", "Now the invoices.", "human"))
            desk.transcript.append(turn("assistant", "Invoices done."))
            out = await call(c, "list_active_sessions")
    assert "news" not in out


async def test_a_name_proposal_is_news_once_for_each_relay(served):
    url, desk = served
    http, client = conversation(url)
    async with http, client as c:
        await call(c, "propose_session_name", session="billing-ab", new_name="billing export", why="now exports")
        first = await call(c, "list_active_sessions")
        again = await call(c, "list_active_sessions")
        other = await call(c, "list_active_sessions", handle="Rowan")
    said = 'billing-ab: proposes the name "billing export" (now exports)'
    assert first["news"].startswith(f"[Juniper] {said}") and "owner_chose" in first["news"]
    assert "news" not in again
    assert other["news"].startswith(f"[Rowan] {said}")


class SignInDue:
    """Stands in for the work page's board: Claude Code's sign-in runs out soon."""

    def _sign_in(self):
        return [
            {"id": "claude-login", "text": "Claude Code's sign-in runs out on 2026-11-16. Run claude and type /login."}
        ]

    def changed(self):
        return None


async def test_a_sign_in_running_out_is_told_to_each_relay_once_a_day(tmp_path, world):
    # The work page that says so isn't used here, so the relay is told instead (owner, 2026-11-14).
    root, live = world
    desk = Desk(live, str(root / "billing"))
    async with bridge(
        tmp_path, desk, Store(tmp_path / "bridge.db"), work_board=SignInDue(), watch_interval=0.05
    ) as url:
        await asyncio.sleep(0.3)  # the watcher asks the board in the background
        http, client = conversation(url)
        async with http, client as c:
            first = await call(c, "list_active_sessions")
            again = await call(c, "list_active_sessions")
        http, client = conversation(url)
        async with http, client as c:
            other = await call(c, "list_active_sessions", handle="Rowan")
    said = "Claude Code's sign-in runs out on 2026-11-16. Run claude and type /login."
    assert first["news"] == f"[Juniper] {said}"
    assert "news" not in again
    assert other["news"] == f"[Rowan] {said}"


async def test_a_call_without_an_mcp_session_is_a_relay_too(served):
    # The Claude app's typed chats speak the MCP version without sessions (seen 2026-11-15): no
    # call carries a connection id, so the bridge can't tell its calls apart by itself. Its first
    # send still gets a handle to pass on; passed, it brings the news like a voice call's.
    url, desk = served
    http = create_mcp_http_client(headers={"Authorization": f"Bearer {TOKEN}"})
    async with http, Client(streamable_http_client(f"{url}/mcp", http_client=http), mode="auto") as c:
        sent = await call(c, "message_active_session", session="billing-ab", message="Run the export.", handle=None)
        assert sent.get("handle") and "pass it as handle" in sent.get("next_step", "")
        desk.transcript.append(turn("assistant", "Export done."))
        later = await call(c, "list_active_sessions", handle=sent["handle"])
    assert "billing-ab" in later.get("news", "") and "reply to you" in later["news"]


async def test_a_session_whose_reply_a_relay_has_not_read_is_not_stopped(tmp_path, world):
    # Seen 2026-11-15: the Coordinator stopped a session whose reply the voice relay's news had
    # shown as "reply to you" for several calls; the reply could then only be read by resuming it.
    root, live = world
    desk = Desk(live, str(root / "billing"))
    store = Store(tmp_path / "bridge.db")
    store.record_started("sid-1", "billing-ab", desk.cwd)
    stopped = []

    def stop_window(pid):
        stopped.append(pid)
        desk.gone()

    async with bridge(tmp_path, desk, store, stop_window=stop_window) as url:
        http, client = conversation(url)
        async with http, client as c:
            await call(c, "message_active_session", session="billing-ab", message="Clean up your branches.")
            desk.transcript.append(turn("assistant", "Branches cleaned up."))
            told = await call(c, "list_active_sessions")
            refused = await stop_from_elsewhere(url, {"name": "billing-ab"})
            anyway = await stop_from_elsewhere(url, {"name": "billing-ab", "even_unread": True})
    assert "reply to you" in told["news"]
    assert refused["status"] == "reply_unread" and refused["unread_by"] == [HANDLE] and stopped == [desk.pid]
    assert anyway["status"] == "stopped"


async def stop_from_elsewhere(url, args):
    """stop_active_session from a conversation of its own, such as the Coordinator's."""
    http, client = conversation(url)
    async with http, client as c:
        res = await c.call_tool("stop_active_session", args)
    assert not res.is_error, res.content
    return res.structured_content


async def test_a_session_messaged_by_its_number_is_followed(served):
    """The lists give each session a short number any tool takes, but a send by it followed nothing: the
    relay got no handle and never heard of the reply."""
    url, _desk = served
    http, client = conversation(url)
    async with http, client as c:
        number = str((await call(c, "list_active_sessions"))["sessions"][0]["number"])
        await call(c, "message_active_session", session=number, message="How far is the export?")
        assert "billing-ab" in (await call(c, "list_active_sessions"))["news"]
        assert (await call(c, "follow_session", session=number, follow=False))["status"] == "not_followed"
