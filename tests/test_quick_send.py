"""A send that returns as soon as the message is in: nothing slow comes before it.

Seen on 2026-12-24: a send to the chief took 4.8 s to reach the bridge, which had forgotten the
app's MCP session, and 4.5 s in it, 4.3 of them reading a conversation of 540 MB for the first time
since the bridge's start. The Claude app moves a call past about 10 s to the background."""

import asyncio
import json
import threading
import time

from claude_agent_sdk import project_key_for_directory
from test_news import Desk, bridge, call, conversation, world  # noqa: F401
from test_relayed import from_a_claude_code_session

from claude_voice import read_ahead, tool_calls, transcripts
from claude_voice import server as server_module
from claude_voice.store import Store

HEADERS = {"Accept": "application/json, text/event-stream", "mcp-protocol-version": "2025-06-18"}


async def post(client, body, session=None, token=None):
    headers = {**HEADERS, "Authorization": f"Bearer {token}", **({"mcp-session-id": session} if session else {})}
    return await client.post("/mcp", json={"jsonrpc": "2.0", **body}, headers=headers)


def send(message, **more):
    arguments = {"session": "billing-ab", "message": message, **more}
    return {"id": 2, "method": "tools/call", "params": {"name": "message_active_session", "arguments": arguments}}


def answered(response):
    line = next(line for line in response.text.splitlines() if line.startswith("data: {"))
    return json.loads(line.removeprefix("data: "))["result"]["structuredContent"]


async def test_a_running_session_s_conversation_is_read_before_a_call_needs_it():
    read, running = [], [{"sessionId": "a", "cwd": "/x"}, {"sessionId": "b", "cwd": "/x"}]

    def reading(sid, cwd):
        read.append((sid, threading.current_thread() is threading.main_thread()))

    task = asyncio.create_task(
        read_ahead.keep_read(
            lambda: list(running), lambda d: d["sessionId"] in {s for s, _ in read}, reading, every=0.01
        )
    )
    await asyncio.sleep(0.1)
    running.append({"sessionId": "c", "cwd": "/x"})  # started since
    await asyncio.sleep(0.1)
    task.cancel()
    assert read == [("a", False), ("b", False), ("c", False)]  # once each, off the event loop


async def test_the_served_bridge_reads_its_running_sessions_as_soon_as_it_starts(tmp_path, world):  # noqa: F811
    root, live = world
    desk = Desk(live, str(root / "billing"))
    looked = []

    def read(sid, cwd):
        looked.append(sid)
        return list(desk.transcript)

    async def none():
        return []

    path = tmp_path / "projects" / project_key_for_directory(desk.cwd) / "sid-1.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("{}\n", encoding="utf-8", newline="")
    watched = {"watch_interval": 60.0, "background_jobs": none, "take_up_compactions": False}
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db"), read=read, **watched):
        await asyncio.sleep(0.5)
    assert looked and set(looked) == {"sid-1"}


async def test_a_failed_look_does_not_end_the_reading_ahead():
    looks = []

    def running():
        looks.append(1)
        if len(looks) == 1:
            raise OSError("gone")
        return []

    task = asyncio.create_task(read_ahead.keep_read(running, lambda d: True, lambda s, c: None, every=0.01))
    await asyncio.sleep(0.1)
    task.cancel()
    assert len(looks) > 1


async def test_a_send_reads_a_conversation_it_hasn_t_read_off_the_event_loop(tmp_path, world, monkeypatch):  # noqa: F811
    root, live = world
    desk = Desk(live, str(root / "billing"))
    transcript = desk.transcript
    on_loop, reads = threading.main_thread(), []

    class Conversation(list):
        """What the bridge reads; `list()` of it is one reading."""

        def __iter__(self):
            reads.append(threading.current_thread() is on_loop)
            return super().__iter__()

    desk.transcript = Conversation(transcript)
    async with bridge(tmp_path, desk, Store(tmp_path / "bridge.db")) as url:
        http, client = conversation(url)
        async with http, client as c:
            reads.clear()
            await call(c, "message_active_session", session="billing-ab", message="Run the export.")
    assert reads[0] is False


def test_two_readings_of_one_conversation_at_once_read_it_once(tmp_path, monkeypatch):
    path = tmp_path / project_key_for_directory("/x") / "sid.jsonl"
    path.parent.mkdir()
    line = {"type": "user", "message": {"role": "user", "content": "hi"}}
    path.write_text((json.dumps(line) + "\n") * 50, encoding="utf-8", newline="")
    parsed, lean = [], transcripts._lean

    def slow(raw):
        parsed.append(1)
        time.sleep(0.002)
        return lean(raw)

    monkeypatch.setattr(transcripts, "_lean", slow)
    assert not transcripts.is_read("sid", "/x", tmp_path)
    got = []
    threads = [
        threading.Thread(target=lambda: got.append(len(transcripts.read_raw_transcript("sid", "/x", tmp_path))))
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got == [50, 50] and len(parsed) == 50
    assert transcripts.is_read("sid", "/x", tmp_path) and transcripts.is_read("no-such", "/x", tmp_path)


async def test_a_caller_is_looked_for_once_and_its_call_is_not_held_up_for_it(tmp_path, world, monkeypatch):  # noqa: F811
    """Claude Code writes most calls into its transcript only with their result, so the second spent
    looking again, in every tool, found next to nothing."""
    looks, posted = [], []
    find, note_for = tool_calls.session_of_tool_use, server_module.unplaced_note
    monkeypatch.setattr(server_module.tool_calls, "session_of_tool_use", lambda *a: (looks.append(a[0]), find(*a))[1])
    # The note is written just before the message is posted.
    monkeypatch.setattr(server_module, "unplaced_note", lambda *a: (posted.append(len(looks)), note_for(*a))[1])
    unplaced = {"claudecode/toolUseId": "toolu_in_no_transcript_yet"}
    sent = ("message_active_session", {"session": "billing-ab", "message": "Go."})
    [note] = await from_a_claude_code_session(tmp_path, world, (*sent, unplaced))
    assert "the session the message says it's from" in note
    assert posted == [2]  # one look for the handle, one for the note
