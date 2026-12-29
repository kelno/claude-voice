"""Upstream's test that no voice tool reaches the owner's yes on a refused call, for the fork.

Upstream scans the source for every call named decide, grant or refused, and the fork has calls of
its own under those names that have nothing to do with the refused-call queue: the passkey page's
`confirmations.decide`, folder access's `grant`, the rename rules' `refused`, and the hook route's
`self.decide`, where blocked_calls.py answers a background session's approval. So the same scan
here leaves those out by what they are called on, and still finds any other caller of the queue.

The fork's own; upstream's copy in tests/test_refused_api.py is skipped by name (tests/not_here.py).
"""

import ast
from pathlib import Path

SRC = Path(__file__).parent.parent / "src" / "claude_voice"

#: The fork's own calls under the queue's names, by file, name and what they are called on.
FORKS_OWN = {
    ("api.py", "decide", "self"),
    ("server.py", "decide", "confirmations"),
    ("server.py", "grant", "manager.access"),
    ("server.py", "refused", "session_names"),
}


def test_no_voice_tool_reaches_the_owner_s_yes():
    callers = []
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in ("decide", "grant", "refused"):
                    on = ast.unparse(node.func.value)
                    if (path.name, node.func.attr, on) not in FORKS_OWN:
                        callers.append((path.name, node.func.attr))
    assert sorted(set(callers)) == [("api.py", "refused"), ("hook_records.py", "grant")]
