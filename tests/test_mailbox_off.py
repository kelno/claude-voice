"""The voice mailbox switched off (`[features] off` names `mailbox`), as the fork reads it.

Upstream's own test hears the reply through `whats_new`, which the fork retired. Nothing here
confirms a reply heard, and only confirmed replies are ever deleted, so a mailbox left on would
keep every reply to the courier for good.
"""

import pytest
from fakes import FakeClaude
from test_live import live, root  # noqa: F401  (fixtures)

from claude_voice import config, mailbox, transcripts
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

SHOWN = "Reply from fuel-mcp: Diesel is 21.90 today."


@pytest.mark.parametrize("off", [frozenset({"mailbox"}), frozenset()])
def test_the_mailbox_keeps_no_reply_while_it_is_off(tmp_path, root, live, monkeypatch, off):  # noqa: F811
    monkeypatch.setattr(transcripts._courier, "on_reply", None)  # put back after the test
    store = Store(tmp_path / "b.db")
    build_server(
        SessionManager(store, project_root=root, client_factory=FakeClaude()),
        conversations=lambda **k: [],
        live_dir=live,
        repo_config=config.Config(config.Repos(), config.Paths(None, None, None, None), None, features_off=off),
    )
    transcripts._courier.on_reply("fuel-mcp", "Diesel is 21.90 today.")
    kept = mailbox.Mailbox(store.db).unread()
    assert [m["text"] for m in kept] == ([] if off else [SHOWN])
