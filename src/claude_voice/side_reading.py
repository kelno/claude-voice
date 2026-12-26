"""What the side session may not read: the files the bridge counts as secret, and no others.

The list is routing.py's own, with secret_places.py's additions and the places PLACES_SETTING names.
The side session gets it twice. As
Claude Code's deny rules for reading, it holds for whatever the copy opens: a file by its path or
through a symbolic link, a search over a folder, which skips the secret files in it, and a file the
question names with an @, which no hook sees. The hook refuses a call that names a secret too, saying
why, and tells what no such rule can: that the file is a hard link to one of routing.SECRET_HOMES. A
hard link to another secret, or one a search or an @ meets, stays open, but only someone who could
read the secret can have made the link.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import routing, secret_places

log = logging.getLogger(__name__)

#: The setting that names this computer's own secret places: absolute paths, separated by commas, each
#: closed with all it holds, and by its real path too when it is a link. A place is a plain path.
PLACES_SETTING = "CLAUDE_VOICE_SECRET_PLACES"
#: What that setting named when the bridge was built, as patterns.
named_places: list[str] = []
#: Where a reading tool names what it opens.
PATH_FIELDS = ("file_path", "path", "notebook_path")
REFUSED = "The side session can't open {path}, since the bridge counts it as a file that holds secrets. Say so."
UNCHECKED = "The side session can't open this, since the bridge couldn't tell whether it holds secrets. Say so."


def configure(setting: str) -> None:
    """Take this computer's own places from the setting's value."""
    home = f"{Path.home()}/"
    named_places.clear()
    for place in filter(None, (part.strip().rstrip("/") for part in setting.split(","))):
        # Claude Code's rules and the hook read a wildcard or a bracket in different ways.
        # RULE: a secret place that is no plain absolute path is reported and the others still count
        if not place.startswith("/") or re.search(r"[*?\[\]\\]", place):
            log.warning("%s names %r, which is no plain absolute path, so it closes nothing", PLACES_SETTING, place)
            continue
        for path in dict.fromkeys((place, os.path.realpath(place))):
            found = f"*/{path.removeprefix(home)}" if path.startswith(home) else path
            named_places.extend([found, f"{found}/*"])


def patterns() -> list[str]:
    """The whole list, each pattern for a full path. A place under the home folder counts under any
    folder, so that a snapshot or a backup of the home folder is no way around it."""
    anywhere = [*routing.HOME_SECRETS, *routing.SECRET_NAMES, *routing.SECRET_HOMES]
    anywhere += [f"{home}/*" for home in routing.SECRET_HOMES]
    everything = [*routing.SECRET_FILES, *(f"*/{p}" for p in anywhere), *secret_places.SYSTEM, *named_places]
    return list(dict.fromkeys(everything))


def deny_rules() -> list[str]:
    """The list as Claude Code's own rules, where `*` stays within a folder and `**` crosses them."""
    rules = []
    for pattern in patterns():
        # In the list, a leading * stands for the folders above; in "*secrets.yaml*", for part of a name too.
        rest = re.sub(r"^\*/?(?=[./])", "", pattern).removeprefix("/") if pattern[0] == "*" else pattern
        rest = re.sub(r"/\*$", "/**", rest)
        rest = re.sub(r"/\*(?=/)", "/**", rest)
        rest = re.sub(r"/\*(?=[^*/])", "/**/*", rest)
        rules.append(f"Read(/{rest})" if rest[0] == "/" else f"Read(//**/{rest})")
    return rules


def _is_secret(path: str, cwd: str) -> bool:
    full = os.path.abspath(os.path.join(cwd, os.path.expanduser(path)))
    for seen in (full, os.path.realpath(full)):
        # With its slash, a folder matches the pattern that names what is in it.
        if any(fnmatch.fnmatch(name, pattern) for pattern in patterns() for name in (seen, f"{seen}/")):
            return True
    place = routing.Place(repo=Path(cwd), scratchpad=None, home=Path.home(), owner="")
    ask = routing.Ask("Read", {}, place, datetime.now(UTC), [], [], None)
    # RULE: the side session opens no secret through a hard link
    return routing.is_secret(full, ask)


def refusal(given: dict[str, Any], cwd: str) -> str | None:
    """Why the side session may not make this reading call, or None when it may."""
    named = [str(given[field]) for field in PATH_FIELDS if given.get(field)]
    try:
        # RULE: the side session opens nothing the bridge counts as secret
        secret = next((path for path in named or [cwd] if _is_secret(path, cwd)), None)
    except Exception:
        # Claude Code lets a call through when its hook fails.
        log.exception("a side session's %s couldn't be checked, so it is refused", ", ".join(named) or cwd)
        # RULE: a path the bridge can't check stays closed to the side session
        return UNCHECKED
    return REFUSED.format(path=secret) if secret else None
