"""Upstream's local port, switched off in the fork until the owner decides.

Upstream's bridge also answers on 127.0.0.1:8812, the one port a request may count as from this
computer on (ADR-CV-026's split, api.from_here). The fork's bridge listens only on its VPN address
and its owner-only hook socket, never on loopback, where anything could hold the port while the
bridge isn't on it (ADR-CV-113). So the port opens only when CLAUDE_VOICE_LOCAL_PORT names one,
and with none, no request counts as from here.

The fork's own; upstream's test of the 8812 default is skipped by name (tests/not_here.py).
"""

import socket

from claude_voice import api, server


def test_the_local_port_is_opened_only_when_one_is_set(tmp_path):
    assert server.load_config({"CLAUDE_VOICE_ROOT": str(tmp_path)}, "stdio").local_port is None
    env = {"CLAUDE_VOICE_ROOT": str(tmp_path), "CLAUDE_VOICE_LOCAL_PORT": "8899"}
    assert server.load_config(env, "stdio").local_port == 8899
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        public = probe.getsockname()[1]
    web = server.web_server(object(), "127.0.0.1", public, None)
    try:
        assert [s.getsockname()[:2] for s in web.sockets] == [("127.0.0.1", public)]
    finally:
        for s in web.sockets:
            s.close()


def test_with_no_local_port_no_request_counts_as_from_here():
    scope = {"server": ("127.0.0.1", api.LOCAL_PORT), "client": ("127.0.0.1", 5000), "headers": []}
    assert not api.from_here(scope, None)
