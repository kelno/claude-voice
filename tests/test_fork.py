"""The side session: a read-only fork of a running session, asked one question (ask_forked_session)."""

import json
import os
import sys

import pytest
from claude_agent_sdk import ClaudeSDKClient
from fakes import FakeClaude, Pause, init, result, say, use_tool
from mcp.client import Client

from claude_voice import fork
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "src"
    (root / "billing").mkdir(parents=True)
    live = tmp_path / "live"
    live.mkdir()
    entry = {
        "pid": os.getpid(),
        "sessionId": "desk-1",
        "cwd": str(root / "billing"),
        "name": "billing-ab",
        "status": "busy",
    }
    (live / f"{os.getpid()}.json").write_text(json.dumps(entry), encoding="utf-8", newline="")
    return tmp_path, root, live


def bridge(world, claude):
    tmp_path, root, live = world
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=claude)
    return build_server(m, conversations=lambda **k: [], live_dir=live, projects_dir=tmp_path / "projects")


async def decide(tool):
    return await fork.refuse_changes({"tool_name": tool, "tool_input": {}}, None, None)


async def test_the_side_session_never_runs_a_tool_that_can_change_anything():
    for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "Bash", "PowerShell", "mcp__x__delete"):
        out = await decide(tool)
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny", tool
    for tool in ("Read", "Grep", "Glob"):
        assert await decide(tool) == {}, tool


CLAUDE_READING_A_PICTURE = """#!{python}
import json, sys

def out(line):
    print(json.dumps(line), flush=True)

if "--version" in sys.argv or "-v" in sys.argv:
    print("2.1.347 (Claude Code)")
    sys.exit()
for line in sys.stdin:
    said = json.loads(line)
    if said.get("type") == "control_request":
        answer = {{"subtype": "success", "request_id": said["request_id"], "response": {{}}}}
        out({{"type": "control_response", "response": answer}})
    elif said.get("type") == "user":
        picture = {{"type": "base64", "media_type": "image/png", "data": "A" * 1_200_000}}
        got = {{"type": "tool_result", "tool_use_id": "t", "content": [{{"type": "image", "source": picture}}]}}
        out({{"type": "user", "message": {{"role": "user", "content": [got]}}, "session_id": "s"}})
        end = {{"duration_ms": 1, "duration_api_ms": 1, "is_error": False, "num_turns": 2, "session_id": "s"}}
        out({{"type": "result", "subtype": "success", **end, "result": "It shows the board."}})
"""


async def test_a_side_session_can_read_a_picture_over_one_megabyte(tmp_path, monkeypatch):
    """The SDK ended the side session on a line over 1 MiB, so a question about a large screenshot failed."""
    claude = tmp_path / "claude"
    claude.write_text(CLAUDE_READING_A_PICTURE.format(python=sys.executable), encoding="utf-8", newline="")
    claude.chmod(0o755)
    monkeypatch.setattr(fork.procs, "claude_or_fail", lambda: str(claude))
    out = await fork.ask(ClaudeSDKClient, "desk-1", str(tmp_path), "What does the screenshot show?", 20)
    assert out["status"] == "answered" and out["answer"] == "It shows the board."


async def test_a_question_goes_to_a_fork_of_the_session_and_its_answer_comes_back(world):
    claude = FakeClaude(
        [
            init("fork-1"),
            use_tool("Read", {"file_path": "billing.py"}),
            say("Checked."),
            result("The export is in billing.py.", "fork-1"),
        ]
    )
    async with Client(bridge(world, claude)) as c:
        res = await c.call_tool("ask_forked_session", {"session": "billing-ab", "question": "Where is the export?"})
    assert not res.is_error, res.content
    out = res.structured_content
    assert out["status"] == "answered"
    assert out["answer"] == "The export is in billing.py."
    assert out["tools_used"] == {"Read": 1}
    client = claude.clients[0]
    assert client.options.resume == "desk-1" and client.options.fork_session is True
    assert client.options.cwd == str(world[1] / "billing")
    assert client.options.hooks["PreToolUse"][0].hooks == [fork.refuse_changes]
    [prompt] = client.prompts
    assert fork.SIDE_SESSION_NOTE in prompt and "Where is the export?" in prompt


async def test_a_side_session_that_works_past_its_lifetime_is_stopped_and_says_so():
    # The bridge gives a fork FORK_LIFETIME_SECONDS in the background; here a short one.
    claude = FakeClaude([init("fork-1"), Pause()])
    out = await fork.ask(claude, "desk-1", "/x", "?", 0.1)
    assert out["status"] == "timed_out"
    assert claude.clients[0].interrupted.is_set()


class TurnByTurn:
    """Like the real client: each receive_response ends at a result, the next one goes on."""

    def __init__(self, script):
        self.script = list(script)
        self.prompts = []

    def __call__(self, options):
        self.options = options
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def query(self, prompt):
        self.prompts.append(prompt)

    async def interrupt(self):
        return None

    async def receive_response(self):
        while self.script:
            msg = self.script.pop(0)
            yield msg
            if type(msg).__name__ == "ResultMessage":
                return


async def test_a_leftover_empty_turn_before_the_question_is_skipped():
    # Resuming a desktop session first closes a pending internal turn: no model call, no words.
    client = TurnByTurn([result("", "f", num_turns=0), init("f"), say("pong"), result("pong", "f")])
    out = await fork.ask(client, "desk-1", "/x", "ping?", 5)
    assert out["status"] == "answered" and out["answer"] == "pong"


async def test_an_empty_answer_is_an_error_not_an_answer():
    out = await fork.ask(TurnByTurn([result("", "f", num_turns=1)]), "desk-1", "/x", "?", 5)
    assert out["status"] == "error" and out["answer"] == ""
    assert "no answer" in out["detail"]
    failed = await fork.ask(TurnByTurn([result("Prompt is too long", "f", is_error=True)]), "desk-1", "/x", "?", 5)
    assert failed["status"] == "error" and "Prompt is too long" in failed["detail"]


async def test_a_failed_side_session_gives_no_answer():
    """At the usage limit, the limit's own words came back as the answer beside the error."""
    limit = "You've hit your limit"
    claude = FakeClaude([init("fork-1"), say(limit), result(limit, "fork-1", is_error=True)])
    out = await fork.ask(claude, "desk-1", "/x", "?", 5)
    assert out["status"] == "error" and out["answer"] == "" and limit in out["detail"]
