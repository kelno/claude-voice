"""How many calls each tool had over the last seven days, and their average time."""

import os
from datetime import UTC, datetime, timedelta

from mcp.client import Client
from test_health import server

from claude_voice import call_times, calllog
from claude_voice import server as server_module
from claude_voice.store import Store

NOW = datetime(2026, 12, 24, 13, tzinfo=UTC)


def row(tool, ms, ago, **more):
    ended = NOW - ago
    return {
        "tool": tool,
        "at": (ended - timedelta(milliseconds=ms)).isoformat(),
        "ended_at": ended.isoformat(),
        "ms": ms,
        **more,
    }


LONG_AGO = (NOW - timedelta(days=30)).timestamp()


def test_the_call_times_list_the_slowest_tool_first():
    hour = timedelta(hours=1)
    rows = [row("quick", 10, hour), row("slow", 900, hour), row("slow", 100, 2 * hour, outcome="error")]
    rows += [{"tool": "cut"}, row("read", 1, hour) | {"ended_at": "2026-12-24T12:00:00"}]  # damaged lines
    assert call_times.lately(rows, NOW.timestamp(), LONG_AGO)["tools"] == [
        {"tool": "slow", "calls": 2, "average_ms": 500},
        {"tool": "quick", "calls": 1, "average_ms": 10},
    ]


def test_only_the_calls_of_the_last_seven_days_count_in_the_call_times():
    rows = [row("read", 5000, timedelta(days=8)), row("read", 100, timedelta(days=6))]
    assert call_times.lately(rows, NOW.timestamp(), LONG_AGO)["tools"] == [
        {"tool": "read", "calls": 1, "average_ms": 100}
    ]


def test_the_call_times_say_since_when_they_count_not_when_the_first_call_came():
    """From the oldest call, two calls in a week read as two calls in three hours."""
    rows = [row("read", 100, timedelta(hours=3)), row("read", 100, timedelta(hours=2))]
    assert call_times.lately(rows, NOW.timestamp(), LONG_AGO)["from"] == "2026-12-17T13:00:00+00:00"
    assert call_times.lately([], NOW.timestamp(), LONG_AGO)["from"] == "2026-12-17T13:00:00+00:00"
    yesterday = (NOW - timedelta(days=1)).timestamp()
    assert call_times.lately(rows, NOW.timestamp(), yesterday)["from"] == "2026-12-23T13:00:00+00:00"


def test_the_call_that_began_the_log_is_counted():
    """It ends just before the log's file is made."""
    began = (NOW - timedelta(hours=1)).timestamp()
    rows = [row("read", 100, timedelta(hours=1, milliseconds=2))]
    assert call_times.lately(rows, NOW.timestamp(), began)["tools"][0]["calls"] == 1


def test_the_call_times_of_a_log_cut_to_size_begin_at_its_oldest_line(tmp_path):
    clock = [NOW.timestamp()]
    log = calllog.CallLog(tmp_path / "calls.jsonl", Store(tmp_path / "calls.db"), lambda: clock[0], max_lines=3)
    for _ in range(3):
        log.end(log.start("guide", "local", None), "ok", None, 5)
        clock[0] += 60
    os.utime(tmp_path / "calls.jsonl.lock", (LONG_AGO, LONG_AGO))
    rows = log.read()
    assert call_times.counted_since(log, rows[:2]) == LONG_AGO  # nothing cut yet
    assert call_times.counted_since(log, rows) == NOW.timestamp()


def test_a_log_copied_without_its_dates_counts_since_its_oldest_line(tmp_path):
    log = calllog.CallLog(tmp_path / "calls.jsonl", Store(tmp_path / "calls.db"), NOW.timestamp)
    log.end(log.start("guide", "local", None), "ok", None, 5)
    lock = tmp_path / "calls.jsonl.lock"
    os.utime(lock, (NOW.timestamp() + 900, NOW.timestamp() + 900))
    assert call_times.counted_since(log, [{"tool": "damaged"}, *log.read()]) == NOW.timestamp()
    lock.unlink()
    assert call_times.counted_since(log, log.read()) == NOW.timestamp()
    assert call_times.counted_since(log, []) is None


async def test_health_gives_the_call_times_from_the_call_log(tmp_path, monkeypatch):
    async with Client(server(tmp_path)) as c:
        without = (await c.call_tool("health", {})).structured_content["call_times"]
        calls = calllog.CallLog(tmp_path / "calls.jsonl", Store(tmp_path / "calls.db"))
        calls.end(calls.start("fleet_recap", "local", None), "ok", None, 250)
        monkeypatch.setattr(server_module, "CALLS", [calls])
        with_one = (await c.call_tool("health", {})).structured_content["call_times"]
    assert without["tools"] == [] and without["from"] == without["to"]
    assert with_one["tools"][0] == {"tool": "fleet_recap", "calls": 1, "average_ms": 250}
