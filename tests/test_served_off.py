"""Upstream's refused-call queue and page secret, as the fork's served bridge sets them up.

Both are new at the 2026-12-21 resync and off until the owner decides (UPSTREAM.md). The queue
reads every recent transcript whole every few seconds and keeps each tool call's input, to match
the phone hook's PreToolUse records, and the fork's hook runs for PermissionRequest only, so no
call could ever match: the served bridge gives it no place to keep its state, and it never runs.
Nor does it open the claims door, upstream's socket for a role's `cv claim`.
The page secret, once the bridge has one, is the only secret the connector's consent form takes,
so a bridge given one before its file exists refuses every sign-in: it is used only once the
owner has made it (`claude-voice page-secret new`).

The fork's own.
"""

from claude_voice import page_secret, server


def test_the_served_bridge_keeps_no_refused_call_queue_and_opens_no_claims_door():
    # The claims door takes a launched role's `cv claim`, which the switched-off claims go with.
    assert server._refusal_queue(proof=False) == {}


def test_the_page_secret_is_used_only_once_its_file_exists(tmp_path):
    secret = tmp_path / "page-secret"
    assert server._served_page_secret(secret) is None
    secret.write_text("s" * 40, encoding="utf-8", newline="")
    assert isinstance(server._served_page_secret(secret), page_secret.PageSecret)
