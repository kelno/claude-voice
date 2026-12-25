"""The permission prompt a background session's screen shows, and why Claude Code asks (a fork feature).

Claude Code tells its `PermissionRequest` hook which call it asks about and not why (its docs, and seen
with 2.1.347 on 2026-12-25). Only the box it draws says so, such as "Dangerous rm operation on critical
path: /x", and `claude logs` gives what was drawn, as the terminal got it: moves of the cursor and the
characters that changed. So it is drawn again here, on a grid, where a box Claude Code has since taken
away is gone and a word drawn over another reads whole.
"""

from __future__ import annotations

import re
import unicodedata

MAX_PROMPT = 800  # characters of a prompt the relays are given
MAX_REASON = 400
TITLE_LINES = 5  # at most this many between a box's top and its call: the title and the call's description
AT_THE_SCREEN = "/permissions to let auto mode decide"  # what a person there could type, which is no reason
FARTHEST = 5_000  # the last row or column a move reaches, so that no move makes the grid huge

_DRAWN = re.compile(
    r"\x1b\[(?P<args>[0-9;?]*)(?P<move>[A-Za-z])"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # a window's title or a link, which draws nothing
    r"|\x1b(?P<cursor>.)"
    r"|(?P<end>[\r\n])"
    r"|(?P<text>[^\x1b\r\n]+)"
)
_EDGES = str.maketrans({c: " " for c in "╌─│❯"})
_OPTION = re.compile(r"\d\. ")
_MORE = re.compile(r"↑ \d+ more lines?$")


class _Grid:
    """A terminal as far as Claude Code's screen needs one: text, moves of the cursor, and erasing."""

    def __init__(self) -> None:
        self.rows: dict[int, dict[int, str]] = {}
        self.row = self.column = 0
        self.kept = (0, 0)

    def write(self, text: str) -> None:
        for c in text:
            row = self.rows.setdefault(self.row, {})
            # RULE: an accent written apart takes no column of its own
            if unicodedata.combining(c) and self.column - 1 in row:
                row[self.column - 1] += c
                continue
            row[self.column] = c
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
        self.row, self.column = min(self.row, FARTHEST), min(self.column, FARTHEST)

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


def _first_answer(lines: list[str]) -> int | None:
    """Where the numbered answers of the prompt on the screen begin; None when it shows no prompt."""
    return next((i for i in reversed(range(len(lines))) if lines[i].translate(_EDGES).strip().startswith("1. ")), None)


def _dividers(lines: list[str]) -> list[int]:
    return [i for i, line in enumerate(lines) if _only(line, "╌")]


def _box(screen: str) -> list[str]:
    """The lines of the prompt on `screen`, its numbered answers last; none when it shows no prompt."""
    lines = _lines(screen)
    first = _first_answer(lines)
    if first is None:
        return []
    last = max(i for i, line in enumerate(lines) if _OPTION.match(line.translate(_EDGES).strip()))
    # A call that is being made is shown above the box, after a dot, when the box has no line on top. A
    # call stands between two dashed lines, so a line of it that looks like the box's top isn't one.
    dividers = _dividers(lines[:first])
    # RULE: a line inside the call is not taken for the box's top
    above = dividers[-2] if len(dividers) > 1 else first
    tops = [i for i, line in enumerate(lines[:above]) if _only(line, "─") or line.startswith("● ")]
    if not tops and not any("╌" in line for line in lines[:first]):
        return []
    # RULE: a box taller than the screen is read from the top of the screen
    return lines[tops[-1] if tops else 0 : last + 1]


def prompt(screen: str) -> str | None:
    """The permission prompt a session's screen shows, as plain text: the call Claude Code asks about,
    why, the question and the numbered answers, without the drawing around them."""
    said = [" ".join(line.removeprefix("● ").translate(_EDGES).split()) for line in _box(screen)]
    return "\n".join(line for line in said if line)[:MAX_PROMPT] or None


def _shows(lines: list[str], command: str, only_its_end: bool = False) -> bool:
    """Whether `lines` of a box are the call `command`. The box breaks a long line, widens a tab and draws a
    bar beside the call, so where it breaks a line there may have been a space or none, and elsewhere a
    space is one."""
    words = [line.translate(_EDGES).split() for line in lines]
    written = r"\s*".join(r"[^\S\n]+".join(map(re.escape, line)) for line in words if line)
    asked = command.translate(_EDGES).strip()
    return bool(written) and re.search(("" if only_its_end else r"\A") + written + r"\Z", asked) is not None


def _calls_top(lines: list[str], divider: int) -> bool:
    """Whether the dashed line at `divider` opens the box's call: under the box's top and its title, and
    not one the call itself holds."""
    for line in reversed(lines[max(divider - TITLE_LINES - 1, 0) : divider]):
        # RULE: a dashed line inside the call is not taken for where it begins
        if _only(line, "╌"):
            return False
        if _only(line, "─"):
            return True
    return False


def reason(screen: str, command: str) -> str | None:
    """Why Claude Code asks about the shell call `command`, in its own words: what its box says between
    the call and the question. None when the box isn't whole or is about another call: a session told
    another call's reason could take a dangerous call for one that is only badly written."""
    lines = _lines(screen)
    first = _first_answer(lines)
    dividers = _dividers(lines[:first]) if first is not None else []
    if not dividers:
        return None
    end = dividers[-1]
    whole = any(_calls_top(lines, i) and _shows(lines[i + 1 : end], command) for i in dividers[:-1])
    # Of a box taller than the screen, which says so below it, only the end of the call is there, from the
    # screen's top on.
    # RULE: only a box that says it goes on above is matched by the end of its call
    taller = any(_MORE.match(line) for line in lines[first:])
    # RULE: a reason is read only from the box of the call it is asked about
    if not whole and not (taller and _shows(lines[:end], command, only_its_end=True)):
        return None
    said: list[str] = []
    for line in lines[end + 1 : first]:
        # RULE: a prompt's reason ends where its question begins
        if line.startswith(("⚠", "Do you want")):
            why = " ".join(" ".join(said).split())
            # RULE: a reason cut short says so
            return (why if len(why) <= MAX_REASON else why[:MAX_REASON] + "… (cut)") or None
        if not line.startswith(AT_THE_SCREEN):
            said.append(line.translate(_EDGES).strip())
    return None  # no question, so part of the box is missing
