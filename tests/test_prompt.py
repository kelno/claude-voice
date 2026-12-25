"""A permission prompt a background session waits on, read from its screen."""

from fakes import FakeClaude
from live_files import live_session, session_pid
from mcp.client import Client

from claude_voice.prompt_screen import prompt, reason
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

ESC = "\x1b"
SCREEN = (
    f"{ESC}[38;2;153;153;153m● I'll fetch that page now.{ESC}[m\r\n"
    f"● Fetch(https://example.org){ESC}[182C\r\n"
    + "╌" * 60
    + " url: https://example.org/ │ prompt: What is the page's title?\r\n"
    + "╌" * 60
    + " Do you want to allow Claude to fetch this content?\r\n"
    f" {ESC}[1m❯ 1. Yes{ESC}[m\r\n"
    "   2. Yes, and don't ask again for example.org\r\n"
    "   3. No, and tell Claude what to do differently (esc)\r\n"
)


def test_a_permission_prompt_is_read_from_the_screen_without_its_drawing():
    asked = prompt(SCREEN)
    assert asked.startswith("Fetch(https://example.org)")
    assert "Do you want to allow Claude to fetch this content?" in asked
    assert "1. Yes" in asked and "3. No" in asked
    assert ESC not in asked and "╌" not in asked and "I'll fetch" not in asked


def test_a_screen_with_no_prompt_gives_none():
    assert prompt("● Done. The title is Example Domain.\r\n❯ \r\n") is None
    assert reason("● Done. The title is Example Domain.\r\n❯ \r\n") is None


def drawn(call: list[str], why: list[str], row: int = 10) -> str:
    """The box as Claude Code 2.1.347 draws it: from the top of the screen down to its place, each
    line at the cursor, a space between two words only a move of the cursor (seen 2026-12-25)."""

    def words(line):
        out, col = "", 2
        for word in line.split(" "):
            out += f"{ESC}[{col}G{word}"
            col += len(word) + 1
        return out

    lines = ["─" * 60, f"{ESC}[1C{ESC}[1mBash command{ESC}[22m", "", "╌" * 60, *map(words, call), "╌" * 60, ""]
    lines += [
        *map(words, why),
        f"{ESC}[1C{ESC}[38;2;255;193;7m⚠ Claude Code will automatically block this request in 1:59",
    ]
    lines += [
        "",
        " Do you want to proceed?",
        f"{ESC}[1C❯{ESC}[4G1. Yes",
        f"   2. No{ESC}[K",
        "",
        " esc to cancel",
        "─" * 60,
    ]
    return f"{ESC}7{ESC}[H{ESC}[{row}B" + f"{ESC}[K\n".join(lines) + f"{ESC}8"


UNSURE = (
    "Claude Code can't be sure it read this command the way the shell will, so it can't rule out a dangerous removal."
)


def test_a_prompt_s_reason_ends_where_its_question_begins():
    screen = drawn(["F=(a); python3 -c 'print(1)' $F"], [UNSURE, "Read the command first."])
    assert reason(screen) == f"{UNSURE} Read the command first."
    assert "Bash command" in prompt(screen) and UNSURE in prompt(screen) and "2. No" in prompt(screen)
    # What it says a person at the screen can type is no reason.
    rule = ["Rule Bash(echo x-*) from user settings overrides auto mode.", "/permissions to let auto mode decide"]
    assert reason(drawn(["echo x-1"], rule)) == "Rule Bash(echo x-*) from user settings overrides auto mode."
    assert reason(drawn(["echo x-1"], [])) is None  # a box that gives none


def test_a_box_claude_code_took_away_is_not_read():
    # The screen comes as all that was drawn on it, so an answered box is still in there, drawn over.
    first = drawn(["rm -rf /old"], ["Dangerous rm operation on critical path: /old"])
    gone = first + f"{ESC}[1;1H{ESC}[J● Not run"
    assert reason(gone) is None and prompt(gone) is None
    second = gone + drawn(["rm -rf /new"], ["Dangerous rm operation on critical path: /new"], row=3)
    assert reason(second) == "Dangerous rm operation on critical path: /new"


def test_a_box_taller_than_the_screen_is_read_from_the_top_of_the_screen():
    # Its top, with the line above it, is off the screen then.
    tall = drawn([f"echo step {i}" for i in range(5)], ["Dangerous rm operation on critical path: /old"])
    cut = (
        tall.replace("─" * 60, "", 1).replace(f"{ESC}[1C{ESC}[1mBash command{ESC}[22m", "", 1).replace("╌" * 60, "", 1)
    )
    assert reason(cut) == "Dangerous rm operation on critical path: /old"
    assert "echo step 4" in prompt(cut)


async def test_a_background_session_waiting_on_a_prompt_shows_what_it_asks(tmp_path):
    root = tmp_path / "home"
    (root / "billing").mkdir(parents=True)
    live = tmp_path / "live"
    live.mkdir()
    entry = {
        "pid": session_pid(live, "fetcher"),
        "sessionId": "sid-1",
        "cwd": str(root / "billing"),
        "name": "fetcher",
        "kind": "bg",
        "jobId": "job-1",
        "status": "waiting",
        "waitingFor": "permission prompt",
    }
    live_session(live, entry)
    seen = []

    def read_prompt(job_id):
        seen.append(job_id)
        return "Fetch(https://example.org) Do you want to allow Claude to fetch this content? 1. Yes 3. No"

    async def deliver(name, text):
        raise AssertionError("a message would only queue behind the prompt")

    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    srv = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        deliver=deliver,
        read_transcript=lambda sid, directory: [],
        projects_dir=tmp_path / "projects",
        read_prompt=read_prompt,
    )
    async with Client(srv) as c:
        listed = (await c.call_tool("list_active_sessions", {})).structured_content
        asked = (await c.call_tool("ask_active_session", {"session": "fetcher", "message": "hi"})).structured_content
    [row] = listed["sessions"]
    assert row["waiting_for"] == "permission prompt" and "Fetch(https://example.org)" in row["prompt"]
    assert asked["status"] == "needs_input" and "Do you want to allow" in asked["prompt"]
    assert set(seen) == {"job-1"}


def test_a_waiting_prompt_is_read_with_the_claude_code_the_bridge_finds(monkeypatch):
    # The bridge finds Claude Code where the service's PATH may not reach (procs.find); reading a
    # prompt must use the same program as starting or compacting a session does.
    import subprocess

    from claude_voice import jobs, procs

    ran = []

    class Done:
        stdout = SCREEN.encode()

    def run(command, **kwargs):
        ran.append(command)
        return Done()

    installed = "C:/Users/owner/.local/bin/claude.exe"
    monkeypatch.setattr(procs, "find", lambda name: installed if name == "claude" else None)
    monkeypatch.setattr(subprocess, "run", run)
    assert "Fetch(https://example.org)" in (jobs.pending_prompt("job-1") or "")
    assert ran == [[installed, "logs", "job-1"]]


async def test_a_permission_prompt_is_read_off_the_event_loop(tmp_path):
    # Reading it runs `claude logs`, about a second each time; on the event loop, every other
    # call to the bridge would wait that long.
    import asyncio

    root = tmp_path / "home"
    (root / "billing").mkdir(parents=True)
    live = tmp_path / "live"
    live.mkdir()
    entry = {
        "pid": session_pid(live, "fetcher"),
        "sessionId": "sid-1",
        "cwd": str(root / "billing"),
        "name": "fetcher",
        "kind": "bg",
        "jobId": "job-1",
        "status": "waiting",
        "waitingFor": "permission prompt",
    }
    live_session(live, entry)
    on_loop, read = [], []

    def read_prompt(job_id):
        read.append(job_id)
        try:
            asyncio.get_running_loop()
            on_loop.append(job_id)
        except RuntimeError:
            pass  # a worker thread: no loop runs here
        return "Fetch(https://example.org) Do you want to allow Claude to fetch this content? 1. Yes 3. No"

    async def deliver(name, text):
        raise AssertionError("a message would only queue behind the prompt")

    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    srv = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        deliver=deliver,
        read_transcript=lambda sid, directory: [],
        projects_dir=tmp_path / "projects",
        read_prompt=read_prompt,
    )
    async with Client(srv) as c:
        await c.call_tool("ask_active_session", {"session": "fetcher", "message": "hi"})
        await c.call_tool("message_active_session", {"session": "fetcher", "message": "hi"})
        await c.call_tool("wait_for_session", {"session": "fetcher", "wait_seconds": 1})
    assert read and on_loop == []
