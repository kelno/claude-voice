"""A started session that waits at a Claude Code prompt before it runs is reported at once."""

import json
import time

from fakes import FakeClaude
from mcp.client import Client

from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

NEEDS = "approve 1 new project MCP server (vam) — attach to respond"


def blocked_starter(jobs):
    """Stands in for `claude --bg` in a folder whose new .mcp.json server isn't approved yet:
    Claude Code writes the job record, blocked, and no live-session file."""

    async def start(cwd, name, **how):
        record = {"state": "blocked", "needs": NEEDS, "sessionId": "abcd1234-0000", "daemonShort": "abcd1234"}
        (jobs / "abcd1234").mkdir()
        (jobs / "abcd1234" / "state.json").write_text(
            json.dumps({**record, "name": name, "cwd": cwd}), encoding="utf-8", newline=""
        )

    return start


async def test_a_session_waiting_at_a_prompt_before_it_starts_is_reported_at_once_with_the_prompt(tmp_path):
    root, live, jobs = tmp_path / "home", tmp_path / "live", tmp_path / "jobs"
    for d in (root / "vam", live, jobs):
        d.mkdir(parents=True)
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        jobs_dir=jobs,
        start_background=blocked_starter(jobs),
        start_seconds=10.0,
        find_program=lambda n: None,
    )
    began = time.monotonic()
    async with Client(server) as c:
        bad = await c.call_tool("start_active_session", {"folder": "vam", "name": "scene"})
    assert time.monotonic() - began < 5.0  # not the whole start wait
    text = bad.content[0].text
    assert bad.is_error and NEEDS in text and "`claude attach abcd1234`" in text


def test_an_attach_during_a_restart_in_place_says_the_bridge_is_restarting_it():
    # Told Claude Code was bringing it up from an earlier start, the caller heard another cause
    # than a message sent in the same moment, which says the bridge is restarting it (the third
    # review of 2026-12-05).
    from claude_voice import start_blocked

    note = start_blocked.starting("billing", "sid-1", None, restarting=True)["note"]
    assert "The bridge is restarting it in place" in note and "earlier start" not in note
    assert "still bringing" in start_blocked.starting("billing", "sid-1", None)["note"]


def woken_idle(jobs, needs_before):
    """A session's job record before and after Claude Code 2.1.347 wakes it: one a shutdown left
    "blocked" gets `needs` set to Claude Code's own words for a session waiting for its next
    message, 60 ms after the wake, well before the session is listed."""
    from claude_voice import start_blocked

    (jobs / "252eb71d").mkdir(parents=True)
    path = jobs / "252eb71d" / "state.json"
    record = {"state": "blocked", "sessionId": "252eb71d-0000", "daemonShort": "252eb71d", "cwd": "/vault"}
    path.write_text(
        json.dumps(record | ({"needs": needs_before} if needs_before else {})), encoding="utf-8", newline=""
    )
    before = start_blocked.needs_before(jobs, "/vault", lambda d: True)
    path.write_text(json.dumps(record | {"needs": start_blocked.AWAITS_MESSAGE}), encoding="utf-8", newline="")
    return before


def test_a_woken_session_waiting_for_its_next_message_is_not_blocked_on_a_need(tmp_path):
    # Seen 2026-12-23: after a boot, the session that coordinates the owner's other sessions was up
    # a second after its wake, but the bridge reported it stuck at a prompt, so it was never told
    # to run its start-up steps and sat idle for 13 minutes.
    from claude_voice import start_blocked

    before = woken_idle(tmp_path, None)
    assert start_blocked.AWAITS_MESSAGE == "send a prompt to start"
    assert start_blocked.waiting_at_start(tmp_path, "/vault", lambda d: True, before) is None
    assert start_blocked.blocked(tmp_path, "252eb71d") is None


def test_a_session_waiting_for_its_next_message_still_waits_on_nothing(tmp_path):
    from claude_voice import start_blocked

    before = woken_idle(tmp_path, "send a prompt to start")
    assert start_blocked.still_waiting(tmp_path, "/vault", lambda d: True, before) is None
