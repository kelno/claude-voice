"""Reading Claude Code's own transcript file, including messages that arrive mid-turn."""

import json
from types import SimpleNamespace

from claude_agent_sdk import project_key_for_directory

from claude_voice import transcripts
from claude_voice.transcripts import read_raw_transcript, recent_turns


def test_a_transcript_is_read_as_utf8_whatever_the_system_encoding(tmp_path):
    # Claude Code writes UTF-8. Windows reads text as cp1252 by default, where
    # the last byte of a closing quote (E2 80 9D) is not a character at all.
    cwd = "/home/someone/project"
    text = "Renamed “Café del Mar” – done ✓"
    path = tmp_path / project_key_for_directory(cwd) / "sid-1.jsonl"
    path.parent.mkdir(parents=True)
    entry = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}
    path.write_bytes((json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))

    turns = recent_turns(read_raw_transcript("sid-1", cwd, projects_dir=tmp_path), None)
    assert [t["text"] for t in turns] == [text]


def test_peer_messages_that_arrive_mid_turn_are_kept_and_other_meta_entries_are_not(tmp_path):
    cwd = "/home/someone/project"
    lines = [
        {"type": "user", "message": {"role": "user", "content": "Fix the export"}},
        {
            "type": "user",
            "isMeta": True,
            "message": {"role": "user", "content": "<system-reminder>noise</system-reminder>"},
        },
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Working."}]}},
        {
            "type": "user",
            "isMeta": True,
            "origin": {"kind": "peer", "name": "Owner via stemmen"},
            "message": {"role": "user", "content": "Another Claude session sent a message:\nWhich folder?"},
        },
        {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "subagent"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "In billing."}]}},
        {"type": "queue-operation", "operation": "enqueue", "content": "ignored"},
    ]
    path = tmp_path / project_key_for_directory(cwd) / "sid-1.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        "".join(json.dumps(x) + "\n" for x in lines) + '{"type": "user", "trunc', encoding="utf-8", newline=""
    )

    turns = recent_turns(read_raw_transcript("sid-1", cwd, projects_dir=tmp_path), None)
    assert [(t["role"], t["text"]) for t in turns] == [
        ("user", "Fix the export"),
        ("assistant", "Working."),
        ("user", "Another Claude session sent a message:\nWhich folder?"),
        ("assistant", "In billing."),
    ]


def test_a_message_the_relay_channel_delivers_is_kept_as_a_turn(tmp_path):
    # Claude Code records a channel event as a meta line, the way it records a message from
    # another session: dropped with the other meta lines, a relay's message never counted as a
    # turn, so a read left it out and who started the turn was taken from an earlier one.
    cwd = "/home/someone/project"
    text = '<channel source="plugin:relay-channel:claude-voice" via="claude-voice bridge">\nWhich folder?\n</channel>'
    lines = [
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Ready."}]}},
        {
            "type": "user",
            "isMeta": True,
            "origin": {"kind": "channel", "server": "plugin:relay-channel:claude-voice"},
            "message": {"role": "user", "content": text},
        },
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "In billing."}]}},
    ]
    path = tmp_path / project_key_for_directory(cwd) / "sid-1.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8", newline="")

    turns = recent_turns(read_raw_transcript("sid-1", cwd, projects_dir=tmp_path), None, origins=True)
    assert turns[1] == {
        "role": "user",
        "text": text,
        "origin": "channel",
        "source": "plugin:relay-channel:claude-voice",
    }
    assert [t["text"] for t in turns][2] == "In billing."


def test_a_missing_transcript_reads_as_empty(tmp_path):
    assert read_raw_transcript("nope", "/x", projects_dir=tmp_path) == []


def write(path, entries, mode="w"):
    with path.open(mode, encoding="utf-8", newline="") as f:
        f.writelines(json.dumps(e) + "\n" for e in entries)


def test_a_transcript_keeps_only_what_a_person_reads_not_tool_output(tmp_path):
    """Transcripts reach hundreds of megabytes, nearly all of it tool output nobody reads back."""
    path = tmp_path / project_key_for_directory("/w") / "s.jsonl"
    path.parent.mkdir(parents=True)
    huge = "x" * 200_000
    write(
        path,
        [
            {"type": "user", "message": {"content": "Run the tests"}},
            {
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": huge}}]},
            },
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t", "content": huge}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "All green."}]}},
        ],
    )
    msgs = transcripts.read_raw_transcript("s", "/w", tmp_path)
    assert huge not in json.dumps([m.message for m in msgs])
    assert transcripts.recent_turns(msgs, None) == [
        {"role": "user", "text": "Run the tests"},
        {"role": "assistant", "text": "All green.", "tools": ["Bash"]},
    ]


def test_a_growing_transcript_is_read_from_where_it_left_off(tmp_path):
    path = tmp_path / project_key_for_directory("/w") / "g.jsonl"
    path.parent.mkdir(parents=True)
    write(path, [{"type": "user", "message": {"content": "one"}}])
    assert [m.message["content"] for m in transcripts.read_raw_transcript("g", "/w", tmp_path)] == ["one"]
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write(json.dumps({"type": "user", "message": {"content": "two"}}) + "\n")
        f.write('{"type": "user", "message": {"content": "thr')  # still being written
    assert [m.message["content"] for m in transcripts.read_raw_transcript("g", "/w", tmp_path)] == ["one", "two"]
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write('ee"}}\n')
    assert [m.message["content"] for m in transcripts.read_raw_transcript("g", "/w", tmp_path)] == [
        "one",
        "two",
        "three",
    ]


def test_a_model_claude_code_does_not_know_reads_as_a_clear_error_with_what_to_do(tmp_path):
    cwd = "/home/someone/project"
    text = "There's an issue with the selected model (opsu). It may not exist or you may not have access to it."
    entry = {
        "type": "assistant",
        "error": "model_not_found",
        "isApiErrorMessage": True,
        "message": {"role": "assistant", "model": "<synthetic>", "content": [{"type": "text", "text": text}]},
    }
    path = tmp_path / project_key_for_directory(cwd) / "sid-1.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(entry) + "\n", encoding="utf-8", newline="")

    [turn] = recent_turns(read_raw_transcript("sid-1", cwd, projects_dir=tmp_path), None)
    assert turn["text"].startswith(text)
    assert "stop_active_session" in turn["text"] and "start_active_session" in turn["text"]


NOTE = "<task-notification><task-id>{}</task-id><status>completed</status></task-notification>"


def _task_lines(started_at="2026-11-11T23:04:06.725Z"):
    """A shell command and a helper agent started in the background; only the shell's note has come."""
    return [
        {"type": "user", "message": {"role": "user", "content": "sleep 90s, then say done"}},
        {
            "type": "user",
            "timestamp": started_at,
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x"}]},
            "toolUseResult": {"stdout": "", "backgroundTaskId": "bcwyg4e4s"},
        },
        {
            "type": "user",
            "timestamp": started_at,
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2", "content": "y"}]},
            "toolUseResult": {"isAsync": True, "status": "async_launched", "agentId": "a694b47"},
        },
        {
            "type": "user",
            "timestamp": started_at,
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t3", "content": "z"}]},
            "toolUseResult": {"status": "completed", "agentId": "a111"},  # a helper that ran in the turn
        },
        {
            "type": "user",
            "origin": {"kind": "task-notification"},
            "message": {"role": "user", "content": NOTE.format("bcwyg4e4s")},
        },
    ]


def _read(tmp_path, lines):
    path = tmp_path / project_key_for_directory("/w") / "s.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8", newline="")
    return transcripts.read_raw_transcript("s", "/w", tmp_path)


def test_a_background_task_runs_until_its_completion_note(tmp_path):
    msgs = _read(tmp_path, _task_lines())
    assert transcripts.background_tasks(msgs) == ["a694b47"]
    assert transcripts.background_tasks(msgs[:2]) == ["bcwyg4e4s"]


def test_a_task_started_before_the_session_s_restart_is_not_running(tmp_path):
    # A restart ends what the session ran in the background, and no note comes for it.
    msgs = _read(tmp_path, _task_lines())
    restarted = 1794438247000  # 2026-11-11T23:04:07Z, in milliseconds, as the registry keeps it
    assert transcripts.background_tasks(msgs, since_ms=restarted) == []
    assert transcripts.background_tasks(msgs, since_ms=restarted - 5000) == ["a694b47"]


def test_what_a_person_reads_skips_empty_prompts_and_assistant_lines_that_are_not_blocks():
    msgs = [
        SimpleNamespace(type="user", message={"content": "   "}),
        SimpleNamespace(type="user", message={"content": None}),
        SimpleNamespace(type="user", message={"content": [{"type": "text", "text": "a"}, {"type": "text"}]}),
        SimpleNamespace(type="assistant", message={"content": "plain words are not blocks"}),
        SimpleNamespace(type="system", message={"content": "not a turn"}),
        SimpleNamespace(type="assistant", message={"content": [{"type": "tool_use"}, {"type": "text", "text": " "}]}),
        SimpleNamespace(type="assistant", message={"content": [{"type": "text", "text": "done"}]}),
    ]
    assert transcripts.recent_turns(msgs, None) == [
        {"role": "user", "text": "a"},
        {"role": "assistant", "text": "done", "tools": ["?"]},
    ]


def asks(id_, question):
    tool = {"type": "tool_use", "id": id_, "name": "AskUserQuestion", "input": {"questions": [question]}}
    return json.dumps({"type": "assistant", "message": {"content": [tool]}})


def answers(id_):
    return json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id_}]}})


def test_the_open_question_is_the_newest_unanswered_one_and_odd_lines_are_skipped(tmp_path):
    path = tmp_path / project_key_for_directory("/w") / "q.jsonl"
    path.parent.mkdir(parents=True)

    def add(*lines):
        with path.open("a", encoding="utf-8", newline="") as f:
            f.write("".join(line + "\n" for line in lines))

    bare = json.dumps({"type": "assistant", "message": {"content": ["a bare string"]}})
    add(asks("q1", {"question": "First?"}), "not json at all", bare, json.dumps({"type": "user"}), "[1, 2]")
    assert transcripts.open_question("q", "/w", tmp_path) == {"text": "First?", "options": []}
    add(asks("q2", {"question": "Second?"}), asks("q3", {"question": "Third?"}), answers("q3"))
    assert transcripts.open_question("q", "/w", tmp_path) is None  # it went past the second

    add(asks("q5", {"question": "Fifth?", "options": [{"label": "Ja"}, 3]}))
    assert transcripts.open_question("q", "/w", tmp_path) == {"text": "Fifth?", "options": ["Ja"]}
    add(answers("q1"))  # an answer to another question leaves this one open
    assert transcripts.open_question("q", "/w", tmp_path) == {"text": "Fifth?", "options": ["Ja"]}
    add(asks("q4", "not a dict"))
    assert transcripts.open_question("q", "/w", tmp_path) == {"text": "", "options": []}  # q4 asks nothing
    add(answers("q4"))
    assert transcripts.open_question("q", "/w", tmp_path) is None
    assert transcripts.open_question("missing", "/w", tmp_path) is None


def test_a_completion_note_counts_in_every_form_claude_code_records_it(tmp_path):
    # From the command line, the note comes as a queued command, not as a turn of its own.
    lines = _task_lines()[:3] + [
        {"type": "queue-operation", "operation": "enqueue", "content": NOTE.format("bcwyg4e4s")},
        {"type": "attachment", "attachment": {"type": "queued_command", "prompt": NOTE.format("a694b47")}},
    ]
    msgs = _read(tmp_path, lines)
    assert transcripts.background_tasks(msgs) == []
    assert [t["text"] for t in recent_turns(msgs, None)][0] == "sleep 90s, then say done"  # the notes are no turns


def test_a_helper_agent_resumed_runs_again_until_its_next_note(tmp_path):
    # SendMessage to a finished helper agent resumes it in the background; its earlier note
    # doesn't cover the new run.
    resumed = {
        "type": "user",
        "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t4", "content": "r"}]},
        "toolUseResult": {"success": True, "resumedAgentId": "a694b47"},
    }
    done = {"type": "queue-operation", "operation": "enqueue", "content": NOTE.format("a694b47")}
    lines = _task_lines()[:3] + [done, resumed]
    assert transcripts.background_tasks(_read(tmp_path, lines)) == ["bcwyg4e4s", "a694b47"]
    assert transcripts.background_tasks(_read(tmp_path / "again", [*lines, done])) == ["bcwyg4e4s"]


def test_a_task_stopped_with_taskstop_ends_there(tmp_path):
    # TaskStop ends a background task without a completion note: its own result is the end
    # (seen 2026-11-14: a grep moved to the background and stopped at once held the Coordinator
    # "background task still running" for hours, so compact_after_turn gave up).
    stopped = {
        "type": "user",
        "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t5", "content": "s"}]},
        "toolUseResult": {
            "message": "Successfully stopped task: a694b47 (review)",
            "task_id": "a694b47",
            "task_type": "local_agent",
        },
    }
    assert transcripts.background_tasks(_read(tmp_path, [*_task_lines(), stopped])) == []


def uses(id_, name="Bash"):
    tool = {"type": "tool_use", "id": id_, "name": name, "input": {}}
    return json.dumps({"type": "assistant", "message": {"content": [tool]}})


def transcript_of(tmp_path, *lines):
    path = tmp_path / project_key_for_directory("/w") / "q.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8", newline="")


def test_a_question_the_session_went_past_is_not_open(tmp_path):
    interrupted = json.dumps({"type": "user", "message": {"content": "[Request interrupted by user]"}})
    typed = json.dumps({"type": "user", "message": {"content": [{"type": "text", "text": "do the other thing"}]}})
    reminder = json.dumps({"type": "user", "isMeta": True, "message": {"content": "a note from a hook"}})
    for later in (uses("t1"), interrupted, typed):
        transcript_of(tmp_path, asks("q1", {"question": "Old?"}), later)
        assert transcripts.open_question("q", "/w", tmp_path) is None, later
    transcript_of(tmp_path, asks("q1", {"question": "Still open?"}), reminder)
    assert transcripts.open_question("q", "/w", tmp_path) == {"text": "Still open?", "options": []}


def test_a_question_asked_inside_a_subagent_is_not_open(tmp_path):
    side = json.loads(asks("q2", {"question": "Asked inside a subagent?"}))
    side["isSidechain"] = True
    tool = json.loads(uses("t9"))
    tool["isSidechain"] = True
    transcript_of(tmp_path, asks("q1", {"question": "Mine?"}), json.dumps(side), json.dumps(tool))
    assert transcripts.open_question("q", "/w", tmp_path) == {"text": "Mine?", "options": []}


def test_a_session_waiting_on_a_permission_prompt_has_no_open_question(tmp_path):
    transcript_of(tmp_path, asks("q1", {"question": "Open?"}))
    assert transcripts.open_question("q", "/w", tmp_path, waiting_for="input needed") is not None
    assert transcripts.open_question("q", "/w", tmp_path, waiting_for="permission prompt") is None


def enqueued(text, operation="enqueue"):
    return json.dumps({"type": "queue-operation", "operation": operation, "timestamp": "t", "content": text})


def test_a_message_claude_code_queued_is_found_only_past_where_the_transcript_ended(tmp_path):
    # Claude Code writes this line the moment a message reaches the session's inbox, busy or idle
    # (seen 2026-12-11), so it says the message went in (ADR-CV-110).
    path = transcripts.transcript_path(tmp_path, "/w", "q")
    assert path == tmp_path / project_key_for_directory("/w") / "q.jsonl"
    assert transcripts.transcript_end(path) == 0  # not written yet
    transcript_of(tmp_path, enqueued("hello"))
    before = transcripts.transcript_end(path)
    assert transcripts.queued_since(path, 0, "hello")
    assert not transcripts.queued_since(path, before, "hello")  # an earlier one doesn't count
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write(enqueued("hello", "remove") + "\n" + enqueued("hello there") + "\n" + enqueued("hello")[:20])
    assert not transcripts.queued_since(path, before, "hello")  # another text, or a line half written
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write(enqueued("hello")[20:] + "\n")
    assert transcripts.queued_since(path, before, "hello")


def test_a_transcript_rewritten_shorter_is_searched_from_its_start(tmp_path):
    transcript_of(tmp_path, enqueued("a much longer earlier message"), enqueued("x"))
    path = transcripts.transcript_path(tmp_path, "/w", "q")
    before = transcripts.transcript_end(path)
    transcript_of(tmp_path, enqueued("hi"))
    assert transcripts.queued_since(path, before, "hi")


def test_a_peer_message_says_who_sent_it():
    # "unknown" when one of the session's own processes posted it into its inbox, as the bridge's
    # channel does; a session's SendMessage gives its address (seen 2026-12-11).
    posted = {
        "type": "user",
        "isMeta": True,
        "origin": {"kind": "peer", "from": "unknown"},
        "message": {"content": "x"},
    }
    sent = {"type": "user", "isMeta": True, "origin": {"kind": "peer", "from": "uds:p"}, "message": {"content": "y"}}
    leant = [transcripts._lean(json.dumps(e).encode()) for e in (posted, sent)]
    assert [t["source"] for t in recent_turns(leant, origins=True)] == ["unknown", "uds:p"]


def test_a_transcript_that_cant_be_read_counts_as_not_queued_yet(tmp_path, monkeypatch):
    # The message is already in by then, so an error here must not reach the sender as a failed
    # send, which they would repeat; the bridge looks again until its limit (ADR-CV-110).
    transcript_of(tmp_path, enqueued("hello"))
    path = transcripts.transcript_path(tmp_path, "/w", "q")

    def locked(*args, **kwargs):
        raise PermissionError("locked by another process")

    monkeypatch.setattr(type(path), "open", locked)
    assert transcripts.queued_since(path, 0, "hello") is False
    monkeypatch.setattr(type(path), "stat", locked)
    assert transcripts.transcript_end(path) == 0
