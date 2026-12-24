"""Which folders the bridge may reach: the root, folders the owner opened, never the closed ones.

See decisions/ADR-CV-101. A folder is "open" when it is the root or a granted folder, or
under one; "closed" when it is inside a closed folder, or holds one; otherwise it is
"not_open", and the owner can open it with open_folder. One exception: a scratch folder
the Claude desktop app makes for a session opens even though it sits inside AppData.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
import time
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:  # only for its type: access sits with the store, among the foundations
    from .store import Store

State = Literal["open", "not_open", "closed"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS access_grants(folder TEXT PRIMARY KEY, granted_at REAL NOT NULL);
"""

HOME_SECRETS = (".ssh", ".gnupg", ".claude", ".config/claude-voice", "AppData")


def default_denied(home: Path | None = None) -> list[Path]:
    """The folders kept closed: secrets under the home folder, and the system's own."""
    home = Path(home) if home is not None else Path.home()
    denied = [home / name for name in HOME_SECRETS]
    if sys.platform == "win32":
        for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
            if os.environ.get(var):
                denied.append(Path(os.environ[var]))
    else:
        # Not /var: macOS keeps temporary folders under it.
        denied += [Path(p) for p in ("/etc", "/root", "/boot", "/usr", "/bin", "/sbin", "/System", "/Library")]
    return denied


def default_exempt(home: Path | None = None) -> list[Path]:
    """Patterns of folders opened even inside a closed one: the desktop app's scratch folders.

    Each is a path whose parts may hold wildcards; only a folder at exactly that depth, or
    inside one, matches. Everything above it, such as the app's own storage, stays closed.
    """
    home = Path(home) if home is not None else Path.home()
    # Exact depth, not all of the app's data: the folders above hold its own storage, which may hold
    # credentials; if the app moves its scratch folders, these stop matching and fail safe (ADR-CV-102).
    return [
        home / "AppData" / "Local" / "Claude-Data" / "*" / "scratch-workspaces" / "*" / "*" / "scratch-*",
        home / "AppData" / "Roaming" / "Claude" / "scratch-workspaces" / "*" / "*" / "scratch-*",
    ]


def _under(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def _same(a: str, b: str) -> bool:
    return a.lower() == b.lower() if sys.platform == "win32" else a == b


def _matches(path: Path, pattern: Path) -> bool:
    """Whether `path` is the pattern's folder or inside it, one part per pattern part."""
    want = pattern.parts
    have = path.parts
    if len(have) < len(want):
        return False
    for part, glob in zip(have, want, strict=False):
        if any(c in glob for c in "*?["):
            if not fnmatch.fnmatch(part.lower(), glob.lower()):
                return False
        elif not _same(part, glob):
            return False
    return True


def _resolve_fixed_part(pattern: Path) -> Path:
    """Resolve a pattern up to its first wildcard, so it compares with resolved paths."""
    parts = pattern.parts
    first = next((i for i, part in enumerate(parts) if any(c in part for c in "*?[")), len(parts))
    return Path(*parts[:first]).resolve().joinpath(*parts[first:])


class Access:
    def __init__(self, store: Store, root: Path, denied: Iterable[Path], exempt: Iterable[Path] = ()) -> None:
        self.db = store.db
        self.db.executescript(SCHEMA)
        self.root = Path(root).resolve()
        self.denied = [Path(p).resolve() for p in denied]
        self.exempt = [_resolve_fixed_part(Path(p)) for p in exempt]

    def granted(self) -> list[Path]:
        return [Path(r[0]) for r in self.db.execute("SELECT folder FROM access_grants ORDER BY folder")]

    def base(self, path: str | Path) -> Path | None:
        """The open folder (root or grant) that holds `path`, if any."""
        p = Path(path).resolve()
        for folder in (self.root, *self.granted()):
            if _under(p, folder):
                return folder
        return None

    def _exempted(self, p: Path) -> bool:
        return any(_matches(p, pattern) for pattern in self.exempt)

    def closed_by(self, path: str | Path) -> tuple[str, Path] | None:
        """Why a folder is closed: ("inside", folder) or ("holds", folder); None if it isn't."""
        p = Path(path).resolve()
        inside = next((d for d in self.denied if _under(p, d)), None)
        # RULE: only a Desktop scratch folder is opened inside a denied folder
        if inside is not None and not self._exempted(p):
            return ("inside", inside)
        # Inside the root or an opened folder too (ADR-CV-101): a session in a folder holding a closed
        # one could reach it, so where it sits doesn't open it.
        held = next((d for d in self.denied if _under(d, p)), None)
        # RULE: a folder that holds a closed one is closed inside the root too
        if inside is None and held is not None:
            return ("holds", held)
        return None

    def state(self, path: str | Path) -> State:
        if self.closed_by(path) is not None:
            return "closed"
        return "open" if self.base(path) is not None else "not_open"

    def explain(self, path: str | Path) -> str:
        """A sentence naming the closed folder and how `path` relates to it."""
        why = self.closed_by(path)
        if why is None:
            return f"{Path(path).resolve()} is not closed"
        how, folder = why
        if how == "inside":
            return f"{Path(path).resolve()} is inside {folder}, which is kept closed, so it is never opened"
        return f"{Path(path).resolve()} holds {folder}, which is kept closed, so it is never opened"

    def grant(self, path: str | Path) -> Path:
        """Open a folder and everything under it, for good. Refuses a closed one."""
        p = Path(path).resolve()
        # RULE: a folder holding or inside a denied folder is never granted
        if self.state(p) == "closed":
            raise ValueError(self.explain(p))
        if not p.is_dir():
            raise ValueError(f"not a directory: {p}")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO access_grants VALUES(?,?)", (str(p), time.time()))
        return p

    def revoke(self, path: str | Path) -> Path:
        p = Path(path).resolve()
        with self.db:
            gone = self.db.execute("DELETE FROM access_grants WHERE folder=?", (str(p),)).rowcount
        if not gone:
            raise ValueError(f"{p} was not opened with open_folder, and health lists the opened folders")
        return p


def trust_root(folder: Path) -> Path:
    """The folder Claude Code keys its workspace trust on: the git repository holding `folder`,
    or `folder` itself outside one."""
    for candidate in (folder, *folder.parents):
        if (candidate / ".git").exists():
            return candidate
    return folder


def claude_config() -> Path:
    """Claude Code's own configuration file, which holds the workspace trust it saved per folder.

    Looked up each time it is written, not once at import: a home or CLAUDE_CONFIG_DIR set later
    counts, so a test with a home of its own never writes the owner's real file.
    """
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~").expanduser() / ".claude.json"


def trust_in_claude_code(folder: str | Path, config: Path | None = None) -> str:
    """Mark a folder trusted in Claude Code, as its docs say to do by hand; returns the key set.

    Claude Code refuses to start a background session in a folder it was never trusted in, and
    asks only in a terminal. Its docs give the manual route: `hasTrustDialogAccepted` set to true
    under `projects["<path>"]` in its config file, keyed on the repository root. Everything else
    in the file is kept, and the file is replaced in one step, so a reader never sees half of it.
    Raises OSError or ValueError when the file can't be read or written.
    """
    return _mark_trusted(trust_root(Path(folder).resolve()).as_posix(), config or claude_config())


# Claude Code's own words when it refuses a folder it was never trusted in.
UNTRUSTED = "Workspace not trusted"


def could_not_start(exc: BaseException, folder: str | Path) -> str:
    """What a refused start or wake answers: Claude Code's reason, and for an untrusted folder the
    next step a session can take itself, since Claude Code's own advice (accept its prompt at a
    terminal) is out of a background session's reach (ledger F465)."""
    said = f"Claude Code could not start a session: {exc}"
    # RULE: a start refused for an untrusted folder names open_folder on that folder
    if UNTRUSTED not in str(exc):
        return said
    return (
        f'{said} A session can\'t answer that prompt, so call open_folder with folder "{folder}" instead and'
        " send the owner its link: once they confirm with their passkey, Claude Code trusts the folder,"
        " and the start can be tried again."
    )


def trust_new_folder(folder: str | Path, config: Path | None = None) -> str:
    """Mark a folder the bridge has just made trusted in Claude Code: that folder alone, even inside
    a repository, since the owner approved trust only for it. Returns the key set; raises OSError or
    ValueError when Claude Code's config file can't be read or written."""
    return _mark_trusted(Path(folder).resolve().as_posix(), config or claude_config())


def _mark_trusted(key: str, config: Path) -> str:
    """Set `hasTrustDialogAccepted` under `projects[key]` in Claude Code's config file."""
    # The fork's one writer of Claude Code's trust, for a folder opened by path and one the bridge just
    # made; upstream's transcripts.trust_folder stays unused, as it ignores CLAUDE_CONFIG_DIR and drops
    # a failure silently (UPSTREAM.md).
    for _ in range(REWRITE_TRIES):
        before = config.read_bytes()
        data = json.loads(before.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"{config} is not a JSON object")
        data.setdefault("projects", {}).setdefault(key, {})["hasTrustDialogAccepted"] = True
        if _replaced(config, before, data):
            return key
    raise OSError(f"Claude Code kept rewriting {config}")


# How many times a folder's trust is written into Claude Code's config file, when Claude Code
# rewrites the file at the same moment.
REWRITE_TRIES = 10


def _replaced(config: Path, before: bytes, data: dict[str, Any]) -> bool:
    """Replace Claude Code's config file with `data` in one step, if it is still as read (`before`):
    Claude Code rewrites it while it runs, and its version is kept, with False returned. Raises
    OSError when the file can't be read or written, leaving nothing behind."""
    text = json.dumps(data, indent=2, ensure_ascii=False)
    # Half of an emoji, where Claude Code cut a prompt it keeps in the file, has no UTF-8 of its own.
    # RULE: a config holding half a character is rewritten as it was
    text = re.sub("[\ud800-\udfff]", lambda half: f"\\u{ord(half[0]):04x}", text)
    staged = config.with_name(f"{config.name}.claude-voice-{os.getpid()}")
    try:
        # It holds the owner's account details, and a file written plainly is open to everyone on the computer.
        # RULE: claude code's config stays the owner's alone when the bridge writes it
        handle = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        # RULE: what Claude Code writes to its config meanwhile is kept when a folder is trusted
        if config.read_bytes() != before:
            return False
        os.replace(staged, config)
    finally:
        staged.unlink(missing_ok=True)
    return True


def forget_gone_helpers(prefix: str, config: Path | None = None) -> int:
    """Drop Claude Code's entries for the bridge's helper folders that are gone; say how many.

    Claude Code writes an entry for every folder it runs in and never removes one, so each message
    helper, which runs in a folder of its own, left one behind. Only an entry whose folder is named
    `prefix`... and no longer exists goes. Claude Code rewrites the file while it runs, so the file
    is replaced only if it is still as read; otherwise nothing is written and the next start tries
    again. Never raises: a file that can't be read or written drops nothing.
    """
    config = config or claude_config()
    try:
        before = config.read_bytes()
        data = json.loads(before.decode("utf-8"))
    except (OSError, ValueError):
        return 0
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        return 0
    # RULE: only entries of helper folders that are gone are dropped
    gone = [key for key in projects if Path(key).name.startswith(prefix) and not Path(key).exists()]
    if not gone:
        return 0
    for key in gone:
        del projects[key]
    try:
        return len(gone) if _replaced(config, before, data) else 0
    except OSError:
        return 0
