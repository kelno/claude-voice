"""The permission prompt a background session's screen shows, and why Claude Code asks (a fork feature).

Claude Code tells its `PermissionRequest` hook which call it asks about and not why (its docs, and seen
with 2.1.347 on 2026-12-25). Only the box it draws says so, such as "Dangerous rm operation on critical
path: /x", and `claude logs` gives what was drawn, as the terminal got it: moves of the cursor and the
characters that changed. So it is drawn again here, on a grid, where a box Claude Code has since taken
away is gone and a word drawn over another reads whole.
"""

from __future__ import annotations

import re

MAX_PROMPT = 800  # characters of a prompt the relays are given
MAX_REASON = 400

_DRAWN = re.compile(
    r"\x1b\[(?P<args>[0-9;?]*)(?P<move>[A-Za-z])"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # a window's title or a link, which draws nothing
    r"|\x1b(?P<cursor>.)"
    r"|(?P<end>[\r\n])"
    r"|(?P<text>[^\x1b\r\n]+)"
)
_EDGES = str.maketrans({c: " " for c in "╌─│❯"})
_OPTION = re.compile(r"\d\. ")


class _Grid:
    """A terminal as far as Claude Code's screen needs one: text, moves of the cursor, and erasing."""

    def __init__(self) -> None:
        self.rows: dict[int, dict[int, str]] = {}
        self.row = self.column = 0
        self.kept = (0, 0)

    def write(self, text: str) -> None:
        for c in text:
            self.rows.setdefault(self.row, {})[self.column] = c
            self.column += 1

    def end_line(self, end: str) -> None:
        self.row, self.column = self.row + (end == "\n"), 0

    def cursor(self, said: str) -> None:
        if said == "7":
            self.kept = (self.row, self.column)
        elif said == "8":
            self.row, self.column = self.kept

    def move(self, how: str, args: str) -> None:
        given = [int(n) if n.isdigit() else 0 for n in args.split(";")]
        by = max(given[0], 1)
        if how in "Hf":
            self.row, self.column = by - 1, max(given[1] if len(given) > 1 else 1, 1) - 1
        elif how == "G":
            self.column = by - 1
        elif how in "AB":
            self.row = max(self.row + (by if how == "B" else -by), 0)
        elif how in "CD":
            self.column = max(self.column + (by if how == "C" else -by), 0)
        elif how in "JK":
            self.erase(given[0], whole_screen=how == "J")

    def erase(self, part: int, whole_screen: bool) -> None:
        """Erase from the cursor on (0), up to it (1) or all (2), in its line or on the whole screen."""
        here = (self.row, self.column)

        def stays(row: int, column: int) -> bool:
            if row != self.row and not whole_screen:
                return True
            return (row, column) < here if part == 0 else (row, column) > here if part == 1 else False

        # RULE: a box claude code took away is not read
        self.rows = {r: {c: x for c, x in row.items() if stays(r, c)} for r, row in self.rows.items()}

    def lines(self) -> list[str]:
        return [
            "".join(row.get(c, " ") for c in range(max(row) + 1)).strip() for _, row in sorted(self.rows.items()) if row
        ]


def _lines(screen: str) -> list[str]:
    grid = _Grid()
    for drawn in _DRAWN.finditer(screen):
        if drawn["text"]:
            grid.write(drawn["text"])
        elif drawn["end"]:
            grid.end_line(drawn["end"])
        elif drawn["cursor"]:
            grid.cursor(drawn["cursor"])
        elif drawn["move"]:
            grid.move(drawn["move"], drawn["args"])
    return [line for line in grid.lines() if line]


def _only(line: str, edge: str) -> bool:
    return set(line) == {edge} and len(line) > 1


def _box(screen: str) -> list[str]:
    """The lines of the prompt on `screen`, its numbered answers last; none when it shows no prompt."""
    lines = _lines(screen)
    options = [i for i, line in enumerate(lines) if _OPTION.match(line.translate(_EDGES).strip())]
    first = next((i for i in reversed(options) if lines[i].translate(_EDGES).strip().startswith("1. ")), None)
    if first is None:
        return []
    # A call that is being made is shown above the box, after a dot, when the box has no line on top.
    tops = [i for i, line in enumerate(lines[:first]) if _only(line, "─") or line.startswith("● ")]
    if not tops and not any("╌" in line for line in lines[:first]):
        return []
    # RULE: a box taller than the screen is read from the top of the screen
    return lines[tops[-1] if tops else 0 : options[-1] + 1]


def prompt(screen: str) -> str | None:
    """The permission prompt a session's screen shows, as plain text: the call Claude Code asks about,
    why, the question and the numbered answers, without the drawing around them."""
    said = [" ".join(line.removeprefix("● ").translate(_EDGES).split()) for line in _box(screen)]
    return "\n".join(line for line in said if line)[:MAX_PROMPT] or None


def reason(screen: str) -> str | None:
    """Why Claude Code asks, in its own words: what the box says between the call and the question."""
    box = _box(screen)
    calls_end = max((i for i, line in enumerate(box) if _only(line, "╌")), default=None)
    if calls_end is None:
        return None
    said = []
    for line in box[calls_end + 1 :]:
        # RULE: a prompt's reason ends where its question begins
        if line.startswith(("⚠", "Do you want")) or _OPTION.match(line.translate(_EDGES).strip()):
            break
        if not line.startswith("/"):  # what a person at the screen could type, such as /permissions
            said.append(line.translate(_EDGES).strip())
    return " ".join(" ".join(said).split())[:MAX_REASON] or None
