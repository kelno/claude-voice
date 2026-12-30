"""The launcher: the one way the bridge starts, resumes, stops, renames and lists background sessions
(ADR-CV-116)."""

import ast
import json
from collections import Counter
from pathlib import Path

import pytest

from claude_voice import server, start_blocked
from claude_voice.background_launcher import BackgroundLauncher, Launcher, StartWatch

SID = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
FOLDER = "/src/billing"
PROMPT = "approve 1 new project MCP server (vam) — attach to respond"


class ClaudeCode:
    """Stands in for Claude Code's background sessions, and keeps what it was asked."""

    def __init__(self, says=None):
        self.says, self.asked = says, []

    async def start(self, folder, name, **how):
        self.asked.append(("start", folder, name, how))
        return self.says

    async def wake(self, folder, session_id, **how):
        self.asked.append(("wake", folder, session_id, how))
        return self.says

    async def stop(self, session_id):
        self.asked.append(("stop", session_id))

    async def listing(self):
        return [{"sessionId": SID, "state": "stopped"}]


def launcher(tmp_path, claude=None):
    claude = claude or ClaudeCode()
    return BackgroundLauncher(claude.start, claude.wake, claude.stop, claude.listing, tmp_path / "jobs")


def job(tmp_path, **record):
    path = tmp_path / "jobs" / SID[:8] / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"sessionId": SID, "cwd": FOLDER, **record}), encoding="utf-8", newline="")
    return path


def test_the_background_launcher_fills_the_whole_interface(tmp_path):
    background = launcher(tmp_path)
    assert isinstance(background, Launcher) and isinstance(background.watch(FOLDER, bool), StartWatch)


async def test_a_session_is_started_stopped_and_listed_through_claude_code(tmp_path):
    claude = ClaudeCode()
    background = launcher(tmp_path, claude)
    assert await background.start(FOLDER, "invoices", model="opus") == ""
    await background.stop(SID)
    assert claude.asked == [("start", FOLDER, "invoices", {"model": "opus"}), ("stop", SID)]
    # Finished ones too: a resume needs to know which conversations ran in the background.
    assert await background.list() == [{"sessionId": SID, "state": "stopped"}]


@pytest.mark.parametrize(("prompt", "given"), [(None, {}), ("/compact", {"prompt": "/compact"})])
async def test_a_session_is_resumed_in_place_on_nothing_or_on_a_prompt(tmp_path, prompt, given):
    claude = ClaudeCode(f"  claude attach {SID[:8]}    open in this terminal\n")
    resumed = await launcher(tmp_path, claude).resume(FOLDER, SID, prompt)
    assert claude.asked == [("wake", FOLDER, SID, given)]
    assert resumed.said == claude.says and resumed.copy is None


async def test_a_resume_that_started_a_new_session_instead_says_which(tmp_path):
    # Claude Code did so once for a session whose stop it hadn't settled (ledger F271).
    claude = ClaudeCode("  claude attach 99887766    open in this terminal\n")
    assert (await launcher(tmp_path, claude).resume(FOLDER, SID)).copy == "99887766"


def test_a_session_is_renamed_where_claude_code_reads_its_name(tmp_path):
    record = job(tmp_path, name="old", respawnFlags=["--name", "old"])
    launcher(tmp_path).rename(SID, "new")
    saved = json.loads(record.read_text(encoding="utf-8"))
    assert saved["name"] == "new" and saved["respawnFlags"] == ["--name", "new"]


def test_a_start_stuck_at_a_claude_code_prompt_is_told_from_a_question_the_session_had_asked(tmp_path):
    background = launcher(tmp_path)
    job(tmp_path, state="blocked", needs="Shall I go on?")
    start = background.watch(FOLDER, lambda d: d.get("sessionId") == SID)
    assert start.stuck() is None and start.still_waiting()["needs"] == "Shall I go on?"
    assert background.waits_on(SID)["needs"] == "Shall I go on?"
    job(tmp_path, state="blocked", needs=PROMPT)
    assert start.stuck()["needs"] == PROMPT and start.still_waiting() is None
    job(tmp_path, state="working")
    assert start.stuck() is None and background.waits_on(SID) is None


def test_the_server_reaches_background_sessions_only_through_the_launcher():
    """A way round it is one more place to change when a session runs some other way, a function handed
    on by its name as much as one called. Each name below is there to build the one launcher; the tools
    in serve/ would be handed it, so they add none."""
    tree = ast.parse(Path(server.__file__).read_text(encoding="utf-8"))
    build = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "build_server")
    looks = {"needs_before", "waiting_at_start", "still_waiting", "blocked"}
    assert all(hasattr(start_blocked, look) for look in looks)
    ways = {f"start_blocked.{look}" for look in looks} | {"jobs.rename_job", "BackgroundLauncher", "JobWatch"}
    for way in ("start_background", "stop_background", "wake_background", "background_jobs"):
        ways |= {way, f"jobs.{way}", f"transcripts.{way}"}
    tools = [ast.parse(f.read_text(encoding="utf-8")) for f in (Path(server.__file__).parent / "serve").glob("*.py")]
    assert tools
    names = (n for code in [*build.body, *tools] for n in ast.walk(code) if isinstance(n, ast.Name | ast.Attribute))
    used = Counter(ast.unparse(n) for n in names if isinstance(n.ctx, ast.Load) and ast.unparse(n) in ways)
    assert used == {
        "background_jobs": 2,
        "jobs.background_jobs": 1,
        "wake_background": 2,
        "jobs.wake_background": 1,
        "BackgroundLauncher": 1,
        "stop_background": 1,
        "start_background": 1,
    }
