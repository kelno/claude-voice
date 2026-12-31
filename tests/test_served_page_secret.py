"""Upstream's page secret, as the fork's served bridge sets it up.

New at the 2026-12-21 resync, and the owner keeps it off (UPSTREAM.md). Once the bridge has one, it
is the only secret the connector's consent form takes, so a bridge given one before its file exists
refuses every sign-in: it is used only once the owner has made it (`claude-voice page-secret new`).

The fork's own.
"""

from claude_voice import page_secret, server


def test_the_page_secret_is_used_only_once_its_file_exists(tmp_path):
    secret = tmp_path / "page-secret"
    assert server._served_page_secret(secret) is None
    secret.write_text("s" * 40, encoding="utf-8", newline="")
    assert isinstance(server._served_page_secret(secret), page_secret.PageSecret)
