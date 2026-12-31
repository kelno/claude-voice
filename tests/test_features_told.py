"""The served bridge says at its start which features are off, and warns when none is."""

import asyncio
import logging

import offered_here
import pytest
from mcp.client import Client

from claude_voice import config
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


@pytest.fixture
def started(tmp_path, monkeypatch, caplog):
    """What the log holds once a bridge that watches its sessions has started with these settings."""

    def start(settings: config.Config) -> list[tuple[int, str]]:
        manager = SessionManager(Store(tmp_path / "bridge.db"), project_root=tmp_path)
        bridge = build_server(manager, repo_config=settings, watch_interval=60.0)

        async def connect() -> None:
            async with Client(bridge):
                pass

        with caplog.at_level(logging.INFO, "claude_voice"):
            asyncio.run(connect())
        return [(r.levelno, r.getMessage()) for r in caplog.records if "[features] off" in r.getMessage()]

    return start


def test_the_bridge_names_the_features_that_are_off_as_it_starts(started):
    said = started(offered_here.settings())
    groups = "chosen_session, mailbox, org, plugins, questions, refused, roles"
    assert (logging.INFO, f"switched off in the settings ([features] off): {groups}") in said


def test_a_bridge_that_starts_with_no_feature_switched_off_says_so(started, tmp_path):
    """It names the file it read, which CLAUDE_VOICE_CONFIG may have set to another than the usual one."""
    read = tmp_path / "elsewhere.toml"
    [(level, text)] = started(config.load(read, env={}))
    assert level == logging.WARNING and str(read) in text
