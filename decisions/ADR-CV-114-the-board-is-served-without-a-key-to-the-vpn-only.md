# ADR-CV-114: The board is served without a key, to the VPN only

## Status

Accepted, 2026-12-20, by the owner, choosing among options put to them by the session building the Dashboard note of their vault.

## Context

- The Beads board artifact reads `fleet_recap(beads=True)` through the claude.ai connector. The owner wants the same board in a note of their vault, which Obsidian renders on their own devices, outside claude.ai, where the connector's sign-in doesn't reach.
- Every way into the bridge but the sign-in and confirm pages needs the bridge's login secret or an OAuth token, and either one can do everything the bridge does.
- The bridge is reached through the owner's Nginx proxy, which lets in their VPN and Anthropic's range, and keeps the sign-in and confirm pages to the VPN. The bridge sees every request come from the proxy's VPN address, and Nginx overwrites `X-Forwarded-For` with the real caller's.
- The board holds session content, not only statuses: each session's latest activity line and any pending question as written.

## Options considered

- **A separate key that can only read the board, kept in the vault.** Anyone with the vault files reads the board, and a new secret has to be kept. Turned down (owner).
- **A snapshot of the board written into the vault by a timer.** The session content would sync to every device and to the vault's MCP server, and the board would only be as fresh as the timer. Turned down (owner).
- **No key, the VPN only** (chosen).

## Decision

- The bridge serves the board at `GET /board`, the answer of `fleet_recap(beads=True)` as JSON, and nothing else: it takes no other method and no argument, so it can't write, resume or send anything (owner approved).
- It takes no key. The owner's devices on their VPN read it, their phone included, and nobody else (owner approved).
- Nginx serves the board's path to the VPN only, as it does the sign-in and confirm pages (owner approved).
- The bridge refuses a reader too unless the address it connects from and every address in `X-Forwarded-For` are private, so a caller Nginx forwards from Anthropic's range is refused there should Nginx ever let one by (AI suggestion). The path `/board`, outside `/api/`, whose gate allows only this computer and a tailnet this setup doesn't have (AI suggestion).

## Consequences

- No secret is stored anywhere for the board. Anything on the VPN reads every session's activity line and pending questions without signing in. So who is on the VPN decides who reads it.
- A device on the owner's home network but not on the VPN can't read it, since the bridge listens only on its VPN address.
- The check at the bridge trusts `X-Forwarded-For` only to refuse, never to let in: a private peer that writes a private address there gains nothing it didn't have.
- Each read of the board runs `bd` and reads the sessions' transcripts, about a second, in a worker thread as the `fleet_recap` tool does, so the bridge goes on answering meanwhile.

## Related

- `src/claude_voice/board.py`, `tests/test_board.py`
- ADR-CV-106 (the confirm page, VPN only at the proxy)
