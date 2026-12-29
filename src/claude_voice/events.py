"""The running sessions as the bridge last saw them, and what changed between looks.

A LiveWatcher looks at the running Claude Code sessions every few seconds and keeps the last
look in the database, which tells the bridge, once restarted, what a shutdown interrupted. It
also records status changes (finished, waiting for input, started, ended) as feed entries.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import procs
from .store import Store

SCHEMA = """
CREATE TABLE IF NOT EXISTS live_snapshot(name TEXT, status TEXT, session_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS feed(
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  session TEXT NOT NULL,
  kind TEXT NOT NULL,
  text TEXT,
  folder TEXT
);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


def _keyed_by_session(db: Any) -> None:
    """Convert a last look kept by session name, as it was until 2026-12-24, to one kept by session
    id. A row without an id is dropped: it names no session the bridge could wake."""
    columns = db.execute("PRAGMA table_info(live_snapshot)").fetchall()
    if not any(column[1] == "name" and column[5] for column in columns):
        return
    with db:
        # sqlite3 opens no transaction for a table change by itself, and a conversion left half done
        # already has its new key: the next start would take it for done, with the last look empty.
        # RULE: a conversion of the last look that breaks off leaves it as it was
        db.execute("BEGIN IMMEDIATE")
        db.execute("ALTER TABLE live_snapshot RENAME TO live_snapshot_by_name")
        db.execute(SCHEMA.strip().splitlines()[0])
        db.execute(
            "INSERT OR IGNORE INTO live_snapshot"
            " SELECT name, status, session_id FROM live_snapshot_by_name WHERE session_id IS NOT NULL"
        )
        db.execute("DROP TABLE live_snapshot_by_name")


def read_registry(live_dir: Path) -> list[dict[str, Any]]:
    """Every readable entry in Claude Code's registry of sessions, each with a whole-number pid,
    whether its process still runs or not. The one reader of those files (#286). Claude Code
    names each file after its process, so a file under any other name is not that process's
    record and is skipped (#639)."""
    out = []
    for f in sorted(live_dir.glob("*.json")) if live_dir.is_dir() else []:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            pid = int(d["pid"])
        except (ValueError, KeyError, TypeError, OSError):
            continue  # unreadable
        # RULE: the shared reader skips a live file not named after its pid
        if f.stem != str(pid):
            continue
        out.append(d)
    return out


def read_live(live_dir: Path, alive: Callable[[int], bool] | None = None) -> list[dict[str, Any]]:
    """Claude Code's registry of running sessions, keeping only live processes."""
    running = alive or procs.alive
    return [d for d in read_registry(live_dir) if running(int(d["pid"]))]


#: A running session as the watcher keeps it, under its id: its status, name and folder.
Running = tuple[str | None, str, str]
#: One change: the session's name, what happened, its status now and its folder.
Change = tuple[str, str, str | None, str | None]


def _changes(before: dict[str, tuple[str | None, str]], now: dict[str, Running]) -> list[Change]:
    """What changed between the last look `before` and `now`, both by session id: each session that
    is gone, then starts and status moves in `now`'s order."""
    changes: list[Change] = []
    # RULE: a session that comes back under a new id is said ended then started
    for sid in before.keys() - now.keys():
        changes.append((before[sid][1], "ended", None, None))
    for sid, (status, name, folder) in now.items():
        if sid not in before:
            changes.append((name, "started", status, folder))
        elif before[sid][0] != status:
            kind = _transition(before[sid][0], status)
            if kind:
                changes.append((name, kind, status, folder))
    return changes


class LiveWatcher:
    def __init__(
        self,
        store: Store,
        live_dir: Path,
        root: Path,
        clock: Callable[[], float] = time.time,
        folder_of: Callable[[str | None], str | None] | None = None,
    ) -> None:
        self.db = store.db
        self.db.executescript(SCHEMA)
        _keyed_by_session(self.db)
        self.live_dir = live_dir
        self.root = Path(root).resolve()
        self.clock = clock
        self.folder_of = folder_of  # the bridge's own rule, granted folders included

    def _folder(self, cwd: str | None) -> str | None:
        if self.folder_of is not None:
            return self.folder_of(cwd)
        if not cwd:
            return None
        path = Path(cwd).resolve()
        if path != self.root and self.root not in path.parents:
            return None
        return str(path.relative_to(self.root)) or "."

    def last_seen_live(self) -> set[str]:
        """The ids of the sessions running at the last look, kept across restarts."""
        return {str(r[0]) for r in self.db.execute("SELECT session_id FROM live_snapshot") if r[0]}

    def check(self) -> list[dict[str, Any]]:
        """Diff the running sessions against the last look; record and return the changes."""
        now = self._running()
        rows = self.db.execute("SELECT name, status, session_id FROM live_snapshot").fetchall()
        before = {r[2]: (r[1], r[0]) for r in rows}
        baselined = self.db.execute("SELECT 1 FROM meta WHERE key='baselined'").fetchone()
        changes = _changes(before, now) if baselined else []
        seqs = self._save(now, changes)
        return self.feed_after(min(seqs) - 1) if seqs else []

    def _running(self) -> dict[str, Running]:
        """The named sessions running now in a folder open to the bridge, by session id: by name, of two
        running sessions with one name only one was kept, and after a shutdown the other was neither
        woken nor reported as left down."""
        now = {}
        for d in read_live(self.live_dir):
            folder = self._folder(d.get("cwd"))
            # RULE: two running sessions with one name are both kept in the last look
            if folder is not None and d.get("name") and d.get("sessionId"):
                now[str(d["sessionId"])] = (d.get("status"), str(d["name"]), folder)
        return now

    def _save(self, now: dict[str, Running], changes: list[Change]) -> list[int]:
        """Keep `now` as the last look and add one news item per change; their feed numbers."""
        ts = self.clock()
        with self.db:
            self.db.execute("DELETE FROM live_snapshot")
            self.db.executemany(
                "INSERT INTO live_snapshot VALUES(?,?,?)",
                [(name, status, sid) for sid, (status, name, _) in now.items()],
            )
            self.db.execute("INSERT OR IGNORE INTO meta VALUES('baselined','1')")
            seqs: list[int] = []
            for name, kind, _status, folder in changes:
                cur = self.db.execute(
                    "INSERT INTO feed(ts, session, kind, text, folder) VALUES(?,?,?,?,?)",
                    (ts, name, kind, _live_sentence(name, kind, folder), folder),
                )
                seqs.append(cur.lastrowid or 0)
        return seqs

    def record(self, session: str, kind: str, text: str | None) -> None:
        """Add a news item the watcher did not see itself, e.g. the tree changing shape."""
        with self.db:
            self.db.execute(
                "INSERT INTO feed(ts, session, kind, text, folder) VALUES(?,?,?,?,?)",
                (self.clock(), session, kind, text, None),
            )

    def feed_after(self, seq: int, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT seq, ts, session, kind, text, folder FROM feed WHERE seq>? ORDER BY seq LIMIT ?",
            (seq, limit),
        ).fetchall()
        return [{"seq": r[0], "ts": r[1], "session": r[2], "kind": r[3], "text": r[4], "folder": r[5]} for r in rows]

    def last_seq(self) -> int:
        return self.db.execute("SELECT COALESCE(MAX(seq), 0) FROM feed").fetchone()[0]


def _live_sentence(name: str, kind: str, folder: str | None) -> str:
    return {
        "finished": f"{name} has finished and is waiting.",
        "needs_input": f"{name} needs your input.",
        "working": f"{name} is working.",
        "started": f"{name} started in {folder}.",
        "ended": f"{name} has ended.",
    }.get(kind, f"{name}: {kind}.")


def _transition(old: str | None, new: str | None) -> str | None:
    if new == "waiting":
        return "needs_input"
    if old in ("busy", "shell") and new == "idle":
        return "finished"
    if old in ("idle", "waiting") and new == "busy":
        return "working"
    return None
