# ADR-CV-114: The board is served without a key, to the VPN only

## Status

Accepted, 2026-12-20, by the owner, choosing among options put to them by the session building the Dashboard note of their vault.

## Context

- The Beads board artifact reads `fleet_recap(beads=True)` through the claude.ai connector. The owner wants the same board in a note of their vault, which Obsidian renders on their own devices, outside claude.ai, where the connector's sign-in doesn't reach.
- Every way into the bridge but the sign-in and confirm pages needs the bridge's login secret or an OAuth token, and either one can do everything the bridge does.
- The bridge is reached through the owner's Nginx proxy, which lets in their VPN and Anthropic's range, and keeps the sign-in and confirm pages to the VPN. The bridge sees every request come from the proxy's VPN address, and Nginx overwrites `X-Forwarded-For` with the real caller's.
- The board holds session content, not only statuses. For each running session: its name, folder, state, git branch and changes, context use, its link in the Claude app, its latest activity line and any pending question as written. From the beads store: every open issue's title, labels and whole metadata (the session it is about, what waits, its app link, and the like), and each issue closed in the last day with its close reason.

## Options considered

- **A separate key that can only read the board, kept in the vault.** Anyone with the vault files reads the board, and a new secret has to be kept. Turned down (owner).
- **A snapshot of the board written into the vault by a timer.** The session content would sync to every device and to the vault's MCP server, and the board would only be as fresh as the timer. Turned down (owner).
- **No key, the VPN only** (chosen).

## Decision

- The bridge serves the board at `GET /board`, the answer of `fleet_recap(beads=True)` as JSON, and nothing else: it takes no other method and no argument, so it can't write, resume or send anything (owner approved).
- It takes no key. The owner's devices on their VPN read it, their phone included, and nobody else (owner approved).
- Nginx serves the board's path to the VPN only, as it does the sign-in and confirm pages (owner approved).
- The bridge refuses a reader too unless the address it connects from and every address in `X-Forwarded-For` are private, so a caller Nginx forwards from Anthropic's range is refused there should Nginx ever let one by (AI suggestion). The path `/board`, outside `/api/`, whose gate allows only this computer and a tailnet this setup doesn't have (AI suggestion).
- With no key to stop them, the bridge also refuses a request that names it by any host but its own, the names its MCP endpoint answers to, so a web page can't read the board by pointing its own name at the bridge's address (DNS rebinding) from a browser on the VPN. Readers who come within 15 seconds of each other share one read, a failed one included, so many readers never queue that many reads behind the sessions' own `bd` commands, which run one at a time. The answer carries `Cache-Control: no-store`, and an unreadable store tells the reader only that, the path and what `bd` printed going to the bridge's log (AI suggestion, from the reviews of 2026-12-20).
- The board never answers another web origin: it sends no CORS header, so a script on a web page can't read it even from a browser on the VPN, where the host check doesn't help, since the page would use the bridge's real name. A note in Obsidian reads it with Obsidian's own `requestUrl`, which no origin limits (AI suggestion).

## Consequences

- No secret is stored anywhere for the board. Anything that reaches the bridge from a private address reads all of the above without signing in: the owner's devices through Nginx, but also, where nothing stops them, any VPN peer straight at the bridge's port, skipping Nginx, and anything on the server that can open a connection there from a private address, such as a container whose traffic reaches the VPN. So who can reach the bridge's port decides who reads the board. Both were checked in the owner's setup on 2026-12-23 and did reach the port, and the owner closed them that day: the PC's firewall lets only the server's VPN address reach the port, and the server lets only root and Nginx's user connect to it, dropping what its containers forward there. Checked afterwards: another VPN peer and a container on the server get no answer, and the board still answers through Nginx. A setup without those two rules has the reach described above.
- A device on the owner's home network but not on the VPN can't read it, since the bridge listens only on its VPN address.
- The check at the bridge trusts `X-Forwarded-For` only to refuse, never to let in: a private peer that writes a private address there gains nothing it didn't have.
- `bd list --readonly` refuses to change an issue, but opens the store as a writer to read it: it rewrites the store's manifest with the same content and holds the store for about 0.8 s. So the sessions' own `bd` commands wait behind the board's reads, at most one every 15 seconds, about 5% of the time. A `bd` that takes over 20 s is asked to stop, and killed only 5 s later, since a kill can leave its temporary files in the store.
- Each read lists every issue in the store, closed ones included, which grows with the store. Today the time is `bd` starting (about 0.8 s for 18 issues or for 805), so one read beats two narrower ones, each of which would hold the store's lock as long; worth revisiting once the list itself costs time.
- Each read of the board runs `bd` and reads the sessions' transcripts, about a second, in a worker thread as the `fleet_recap` tool does, so the bridge goes on answering meanwhile.

## Related

- `src/claude_voice/board.py`, `tests/test_board.py`
- ADR-CV-106 (the confirm page, VPN only at the proxy)
