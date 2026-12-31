# Decision records

A decision that costs more to reverse than to take is written down here before
the code that rests on it. A decision that only implements one already taken
is not; it is a commit message.

## The form

Every record is `ADR-CV-NNN-a-short-title.md`, with these sections in
this order:

| Section | Holds |
|---|---|
| Status | Accepted or Proposed, who decided, when; an objection returns it to Proposed |
| Context | what was true when the question arose, with sources where the facts are checkable |
| Options considered | every option weighed, including doing nothing, each with why it was not taken |
| Decision | what was chosen, in one paragraph |
| Consequences | what this costs, what it forecloses, and at least one thing that gets worse |
| Related | the pages it shapes |

Numbers are one sequence and never reused. A record is superseded by a later
one, never edited into a different decision.

In the kelno/claude-voice fork, the fork's own records are numbered from 101,
so upstream's next records never take a number the fork already uses.

Record the process choices too, not only the artefact ones. How a change is
made, and why, is what costs time on every future contribution, and it is the
decision nobody writes down.

## The records

| Id | Decides | Status |
|---|---|---|
| [ADR-CV-001](ADR-CV-001-a-bridge-over-the-agent-sdk.md) | A bridge over the Claude Agent SDK, on the user's subscription | Accepted |
| [ADR-CV-002](ADR-CV-002-oauth-in-the-bridge.md) | The bridge is its own OAuth server, with one owner | Accepted |
| [ADR-CV-003](ADR-CV-003-risky-actions-wait-for-a-spoken-yes.md) | Risky actions wait for a spoken yes | Accepted |
| [ADR-CV-004](ADR-CV-004-reach-open-sessions-by-messaging-not-takeover.md) | Reach sessions open elsewhere by messaging, never by taking them over | Accepted |
| [ADR-CV-005](ADR-CV-005-how-a-change-is-made.md) | How a change is made: tests first, one pull request per change, landed by rebase | Accepted |
| [ADR-CV-006](ADR-CV-006-other-machines-through-the-laptop.md) | Reach other machines through the laptop, with a small agent on each | Accepted |
| [ADR-CV-007](ADR-CV-007-a-phone-agent-and-voice-calls.md) | A phone joins the hub as an agent, under privacy rules every machine keeps | Proposed |
| [ADR-CV-008](ADR-CV-008-approvals-reach-the-phone-when-the-app-is-closed.md) | Approvals reach the phone when the app is closed | Accepted |
| [ADR-CV-009](ADR-CV-009-main-keeps-the-quality-levels.md) | Main keeps the quality levels, so a pull request never records them | Accepted |
| [ADR-CV-010](ADR-CV-010-a-known-plugin-is-approved-again-by-voice.md) | A plugin already approved is updated without typing, or approved again by voice | Accepted |
| [ADR-CV-011](ADR-CV-011-a-short-list-of-owner-actions-is-approved-by-voice.md) | A short, fixed list of the owner's own actions is approved by voice | Accepted |
| [ADR-CV-012](ADR-CV-012-a-session-opens-where-the-owner-is.md) | A session opens where the owner is | Accepted |
| [ADR-CV-013](ADR-CV-013-an-agreed-exception-is-shown-as-exempt.md) | A measure left outside its limit by agreement is shown as exempt, never green | Accepted |
| [ADR-CV-014](ADR-CV-014-each-programme-describes-itself-in-its-own-repository.md) | Each programme describes its org chart in a file in its own repository | Accepted |
| [ADR-CV-015](ADR-CV-015-the-red-run-is-proved-by-ci.md) | The red run is proved by continuous integration, not by a red commit | Accepted |
| [ADR-CV-016](ADR-CV-016-a-plugin-is-installed-from-its-own-manifest.md) | A plugin is installed from a data-only manifest it ships, in the owner's own terminal | Accepted |
| [ADR-CV-017](ADR-CV-017-a-profile-is-an-allow-listed-shape-without-values.md) | A profile is an allow-listed shape, and the values stay with the user | Accepted |
| [ADR-CV-018](ADR-CV-018-a-paired-machine-powers-off-only-on-a-yes-the-hub-signed.md) | A paired machine powers off only on a yes the hub signed, through a helper of its own | Accepted |
| [ADR-CV-019](ADR-CV-019-sessions-live-in-tmux-and-a-private-file-lists-them.md) | Sessions live in tmux, and a private file lists them for recovery | Accepted |
| [ADR-CV-020](ADR-CV-020-a-plugins-tools-come-from-its-manifest-and-wait-alone.md) | A plugin's tools come from its manifest, and a new or changed tool waits alone | Proposed |
| [ADR-CV-021](ADR-CV-021-the-test-suite-has-no-time-cap.md) | The test suite has no time cap: its time is shown, never judged | Proposed |
| [ADR-CV-022](ADR-CV-022-a-recorded-yes-is-checked-against-the-owners-own-turn.md) | A yes the support session recorded is checked against the owner's own turn | Accepted |
| [ADR-CV-023](ADR-CV-023-the-mutation-run-and-ratchet-run-once-per-batch.md) | The mutation run and the ratchet run once per batch | Proposed |
| [ADR-CV-025](ADR-CV-025-a-tap-on-the-phone-lets-one-refused-call-run-once.md) | A tap on the phone lets one refused call run once | Proposed |
| [ADR-CV-026](ADR-CV-026-the-server-builder-is-split-by-moves-one-step-at-a-time.md) | The server builder is split by moves, one step at a time, each proven to change nothing | Proposed |
| [ADR-CV-027](ADR-CV-027-sign-up-closes-once-the-owners-app-is-in.md) | Sign-up closes once the owner's app is in, and the owner opens it from this computer | Proposed |
| [ADR-CV-028](ADR-CV-028-the-phone-page-is-signed-in-by-scanning-a-code-on-the-terminal.md) | The phone page is signed in by scanning a code on the terminal, with a link that works once | Proposed |
| [ADR-CV-029](ADR-CV-029-an-owner-switches-parts-of-the-bridge-off-in-the-settings.md) | An owner switches parts of the bridge off in the settings, never by changing the code, and never a safeguard | Proposed |
| [ADR-CV-030](ADR-CV-030-only-apps-the-owner-names-connect-from-outside.md) | Only the apps the owner names connect to the bridge from outside, by their exact return address | Proposed |
| [ADR-CV-101](ADR-CV-101-folders-outside-the-root-are-opened-by-the-owner.md) | Folders outside the root are opened one at a time, by the owner | Accepted, amended by ADR-CV-102 |
| [ADR-CV-102](ADR-CV-102-desktop-scratch-folders-open-and-clearer-access-names.md) | Desktop scratch folders can be opened, and access is named for what is missing | Accepted |
| [ADR-CV-103](ADR-CV-103-the-side-session-is-a-read-only-fork.md) | The side session is a read-only fork, made anew for each question | Accepted, amended by ADR-CV-104 |
| [ADR-CV-104](ADR-CV-104-the-side-session-works-on-past-the-callers-time-budget.md) | The side session works on past the caller's time budget | Accepted |
| [ADR-CV-105](ADR-CV-105-the-owner-confirms-on-the-apps-card-in-voice.md) | The owner confirms a session's request on the app's card, in a voice chat | Accepted, amended by ADR-CV-106 |
| [ADR-CV-106](ADR-CV-106-the-owner-confirms-with-a-passkey-on-the-bridges-page.md) | The owner confirms with a passkey on the bridge's own page | Accepted |
| [ADR-CV-107](ADR-CV-107-an-idle-session-is-parked-rather-than-stopped.md) | An idle session with Remote Control is parked for Claude Code to close, so it stays in the app's list | Superseded by ADR-CV-112 |
| [ADR-CV-108](ADR-CV-108-the-bridge-handles-every-session-not-only-those-it-started.md) | The bridge handles every session, not only those it started | Accepted |
| [ADR-CV-109](ADR-CV-109-a-call-not-yet-in-its-transcript-gets-a-receipt.md) | A call not yet in its session's transcript gets a receipt, and its retry is told apart by it | Accepted |
| [ADR-CV-110](ADR-CV-110-the-channel-posts-each-message-into-the-sessions-inbox.md) | The channel posts each message into its session's inbox, with no fallback, and a break is said on every send | Accepted, the channel replaced by ADR-CV-111 |
| [ADR-CV-111](ADR-CV-111-the-bridge-posts-into-any-sessions-inbox.md) | The bridge posts each message into any session's inbox itself, whoever started it | Accepted |
| [ADR-CV-112](ADR-CV-112-a-stop-stops-and-a-message-resumes-a-stopped-session.md) | A stop stops at once, and a message through the bridge resumes a stopped session | Accepted |
| [ADR-CV-113](ADR-CV-113-a-background-sessions-permission-prompt-goes-to-the-owner-as-a-passkey-link.md) | A background session's permission prompt goes to the owner as a passkey link | Superseded by ADR-CV-115, but for the hook's socket |
| [ADR-CV-114](ADR-CV-114-the-board-is-served-without-a-key-to-the-vpn-only.md) | The board is served without a key, to the VPN only | Accepted |
| [ADR-CV-115](ADR-CV-115-a-background-sessions-blocked-call-is-asked-about-through-confirm-ask.md) | A background session's blocked call is asked about through confirm_ask | Accepted |
| [ADR-CV-116](ADR-CV-116-sessions-start-resume-and-stop-through-one-launcher.md) | Sessions start, resume and stop through one launcher | Accepted |

What is deliberately left undone, and what would make each worth doing, is
[`deferred.md`](deferred.md). A thing left undone with no trigger is a thing
forgotten.
