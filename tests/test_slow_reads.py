"""A slow read_session_output leaves a line in the bridge's log saying where its time went."""

import re
import threading
import time

import pytest
from mcp.client import Client
from test_rename import Recorder, live, root

from claude_voice import slow_reads, transcripts
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

__all__ = ["live", "root"]  # fixtures


def server(tmp_path, root, live, read):
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root)
    return build_server(m, conversations=lambda **k: [], live_dir=live, deliver=Recorder(), read_transcript=read)


async def read_lines(srv, caplog):
    """The log's slow-read lines after one read."""
    with caplog.at_level("INFO", logger="claude_voice"):
        async with Client(srv) as c:
            res = await c.call_tool("read_session_output", {"session": "math-quest"})
    assert not res.is_error, res.content
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("slow read")]


async def test_a_read_slower_than_two_seconds_is_logged_with_where_its_time_went(
    tmp_path, root, live, monkeypatch, caplog
):
    monkeypatch.setattr(slow_reads, "SLOW_SECONDS", 0.3)

    def slowly(sid, cwd):
        time.sleep(0.4)
        return []

    [line] = await read_lines(server(tmp_path, root, live, slowly), caplog)
    assert re.search(r"^slow read of math-quest: \d+\.\d s, of which .*0\.[4-9] s reading its conversation", line), line
    assert re.search(r"Processor time meanwhile: 0\.\d s by the read itself, \d+\.\d s by the whole bridge$", line)


async def test_a_quick_read_leaves_no_line(tmp_path, root, live, caplog):
    assert await read_lines(server(tmp_path, root, live, lambda sid, cwd: []), caplog) == []


def test_a_wait_for_another_read_of_the_conversation_counts_apart_from_the_reading(tmp_path, monkeypatch):
    steps = slow_reads.Steps()
    token = slow_reads._steps.set(steps)
    path = transcripts.transcript_path(tmp_path, "/work/app", "sid")
    lock = transcripts._reading_now.setdefault(path, threading.Lock())
    lock.acquire()
    threading.Timer(0.3, lock.release).start()
    try:
        with slow_reads.step("reading its conversation"):
            transcripts.read_raw_transcript("sid", "/work/app", tmp_path)
    finally:
        slow_reads._steps.reset(token)
        del transcripts._reading_now[path]
    assert steps.spent["waiting for another read of the same conversation"] >= 0.25
    assert steps.spent["reading its conversation"] < 0.2


async def test_a_slow_read_its_caller_gave_up_on_is_logged_too(monkeypatch, caplog):
    monkeypatch.setattr(slow_reads, "SLOW_SECONDS", 0.0)

    class Ctx:
        method = "tools/call"
        params = {"name": slow_reads.TOOL, "arguments": {"session": "desk"}}

    async def given_up(ctx):
        raise TimeoutError

    with caplog.at_level("INFO", logger="claude_voice"), pytest.raises(TimeoutError):
        await slow_reads.middleware(Ctx(), given_up)
    assert any(r.getMessage().startswith("slow read of desk") for r in caplog.records)
