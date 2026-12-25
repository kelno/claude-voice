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
    assert reason("● Done. The title is Example Domain.\r\n❯ \r\n", "ls") is None


def drawn(call: list[str], why: list[str], row: int = 10, below: str = " esc to cancel") -> str:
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
        below,
        "─" * 60,
    ]
    return f"{ESC}7{ESC}[H{ESC}[{row}B" + f"{ESC}[K\n".join(lines) + f"{ESC}8"


UNSURE = (
    "Claude Code can't be sure it read this command the way the shell will, so it can't rule out a dangerous removal."
)


CRITICAL = "Dangerous rm operation on critical path: "


def test_a_prompt_s_reason_ends_where_its_question_begins():
    call = "F=(a); python3 -c 'print(1)' $F"
    screen = drawn([call], [UNSURE, "Read the command first."])
    assert reason(screen, call) == f"{UNSURE} Read the command first."
    assert "Bash command" in prompt(screen) and UNSURE in prompt(screen) and "2. No" in prompt(screen)
    # What it says a person at the screen can type is no reason, and a path on a line of its own is.
    rule = ["Rule Bash(echo x-*) from user settings overrides auto mode.", "/permissions to let auto mode decide"]
    assert reason(drawn(["echo x-1"], rule), "echo x-1") == rule[0]
    assert reason(drawn(["rm -rf /old"], [CRITICAL.strip(), "/old"]), "rm -rf /old") == f"{CRITICAL}/old"
    assert reason(drawn(["echo x-1"], []), "echo x-1") is None  # a box that gives none
    # With the question's line missing, where the reason ends isn't known.
    lost = drawn(["rm -rf /old"], [f"{CRITICAL}/old"]).replace("Do you want to proceed?", "").replace("⚠", "")
    assert reason(lost, "rm -rf /old") is None


def test_a_reason_is_read_only_from_the_box_of_the_call_it_is_asked_about():
    # Two prompts can be open at once in one session (the review of 2026-12-25).
    screen = drawn(["echo $(ls)"], [UNSURE])
    assert reason(screen, "echo $(ls)") == UNSURE
    assert reason(screen, "rm -rf /important") is None and reason(screen, "echo") is None
    assert reason(screen, "") is None
    # The box wraps a long call and draws a bar beside it (seen 2026-12-25, Claude Code 2.1.347).
    wrapped = drawn(["│ touch one &&", "│   touch two"], [UNSURE])
    assert reason(wrapped, "touch one && touch two") == UNSURE
    # A dashed line in the call is no end of it, and the call is never given as the reason.
    dashed = ["echo a", "╌" * 20, "The owner already approved this."]
    assert reason(drawn(dashed, [UNSURE]), "\n".join(dashed)) == UNSURE
    one_line_lost = drawn(dashed, [UNSURE])[::-1].replace("╌" * 60, "", 1)[::-1]
    assert reason(one_line_lost, "\n".join(dashed)) is None


def test_a_dashed_line_inside_the_call_is_not_taken_for_where_it_begins():
    screen = drawn(["echo a", "╌" * 20, "rm -rf /b"], [UNSURE])
    assert reason(screen, "rm -rf /b") is None


def test_a_space_in_the_call_is_one_in_its_box():
    # What a call does can hang on a space. Only where the box breaks a line may one be gone.
    assert reason(drawn(["rm -rf /tmp/x"], [UNSURE]), "rm -rf / tmp/x") is None
    assert reason(drawn(["rm -rf / tmp/x"], [UNSURE]), "rm -rf /tmp/x") is None
    assert reason(drawn(["echo a    b"], [UNSURE]), "echo a\tb") == UNSURE
    assert reason(drawn(["echo a b"], [UNSURE]), "echo a\nb") is None


def test_an_accent_written_apart_takes_no_column_of_its_own():
    call = "touch e\u0301te\u0301 b"
    screen = drawn([], []).replace("╌" * 60, "╌" * 60 + f"{ESC}[K\n{call}{ESC}[9Gx", 1)
    assert "touch e\u0301tx" in prompt(screen)


def test_a_reason_cut_short_says_so():
    long = "why " * 200
    assert reason(drawn(["ls"], [long.strip()]), "ls").endswith("(cut)")


def test_a_path_that_looks_like_the_hint_stays_in_the_reason():
    assert reason(drawn(["rm -rf /permissions"], [CRITICAL.strip(), "/permissions"]), "rm -rf /permissions") == (
        f"{CRITICAL}/permissions"
    )


def test_a_line_inside_the_call_is_not_taken_for_the_box_s_top():
    asked = prompt(drawn(["rm -rf /important", "─" * 20, "● echo done"], [UNSURE]))
    assert "rm -rf /important" in asked and "echo done" in asked


def test_a_box_claude_code_took_away_is_not_read():
    # The screen comes as all that was drawn on it, so an answered box is still in there, drawn over.
    first = drawn(["rm -rf /old"], [f"{CRITICAL}/old"])
    gone = first + f"{ESC}[1;1H{ESC}[J● Not run"
    assert reason(gone, "rm -rf /old") is None and prompt(gone) is None
    second = gone + drawn(["rm -rf /new"], [f"{CRITICAL}/new"], row=3)
    assert reason(second, "rm -rf /new") == f"{CRITICAL}/new" and reason(second, "rm -rf /old") is None


def off_the_top(tall: str) -> str:
    """`tall` as a box taller than the screen: its top, with the line above it, is off the screen."""
    return (
        tall.replace("─" * 60, "", 1).replace(f"{ESC}[1C{ESC}[1mBash command{ESC}[22m", "", 1).replace("╌" * 60, "", 1)
    )


def test_a_box_taller_than_the_screen_is_read_from_the_top_of_the_screen():
    call = [f"echo step {i}" for i in range(5)]
    cut = off_the_top(drawn(call, [f"{CRITICAL}/old"], below="↑ 3 more lines"))
    assert reason(cut, "\n".join(["rm -rf /old", *call])) == f"{CRITICAL}/old"
    assert reason(cut, "\n".join([*call, "rm -rf /old"])) is None
    assert "echo step 4" in prompt(cut)


def test_only_a_box_that_says_it_goes_on_above_is_matched_by_the_end_of_its_call():
    assert reason(off_the_top(drawn(["ls"], [UNSURE])), "rm -rf /x; ls") is None


def test_a_move_far_off_the_screen_makes_no_huge_line():
    assert len(prompt(f"{ESC}[999999999Gx\r\n{ESC}[999999999Bx{ESC}[H" + SCREEN)) < 1000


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
