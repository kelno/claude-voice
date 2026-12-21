"""Upstream's tests that can't run in the fork, each with why; `tests/conftest.py` skips them.

A test lands here only when what it tests is retired or switched off in a way its own switch
can't undo (a tool the fork removed, a parameter the fork's tools don't take), when it can't run
on the system the fork runs on (NixOS), or when the fork's code needs it in another form, which a
fork test file then holds, named in the reason. UPSTREAM.md says the same for each feature.
`tests/test_not_here.py` fails when an entry names a test that no longer exists.

The fork's own; a file apart, so upstream's test files stay as upstream has them.
"""

MAILBOX = (
    "upstream's voice mailbox is off here: whats_new and session_recap are retired, and the"
    " fork's session tools don't take `ack` (UPSTREAM.md)"
)
OLD_SKILL = "the fork switches every upstream skill off by name, upstream's pointer write-plugin included"
NO_GREP = (
    "counts terms with Git for Windows' grep, which exits with code 1536 and no output when"
    " Python starts it outside Git Bash; upstream runs this tool on Linux, never in CI"
)
NO_BROKER = "the fork has no approval broker: approve, deny and the bridge's own approvals are retired (UPSTREAM.md)"
REPEAT_ASKS = (
    "upstream's repeat protection for ask_active_session (asks_open) is built on upstream's version"
    " of the tool, which the fork replaced; not ported, and put to the owner (UPSTREAM.md)"
)
POPEN_SUITE = (
    "the fork runs each row's pytest through Popen into a file, so a hung row can be stopped;"
    " tests/test_mutation_timeout.py holds this test for that path"
)
SAME_NAMES = (
    "the fork has calls of its own named decide, grant and refused, which a scan by name can't tell"
    " from the refused-call queue's; tests/test_owner_yes_reach.py runs the scan without them"
)
LOCAL_PORT_OFF = "the fork opens no local port unless CLAUDE_VOICE_LOCAL_PORT sets one (tests/test_local_port_off.py)"
HOOK_SOCKET = (
    "the fork's hook reaches the bridge only over its owner-only socket, never a port (ADR-CV-113);"
    " tests/test_hook_socket.py covers how it reaches the bridge"
)
NO_PATH_ENV = (
    "its stand-in for systemctl runs `env` with no PATH, which NixOS's sh can't find: env lives only in /usr/bin there"
)
NO_BRIDGE_RECORDS = "the fork retired sessions run inside the bridge, and with them the bridge's own session records"
POSIX_ONLY = "POSIX paths only: on Windows a backslash is a separator, so the folder isn't a child of tmp_path"

NOT_HERE = {
    "tests/test_api.py::test_the_phone_pages_stream_never_marks_a_reply_heard": MAILBOX,
    "tests/test_mailbox.py::test_whats_new_carries_unread_replies_even_without_a_cursor": MAILBOX,
    "tests/test_mailbox.py::test_whats_new_hands_over_each_reply_once": MAILBOX,
    "tests/test_mailbox.py::test_whats_new_says_when_replies_wait_unheard": MAILBOX,
    "tests/test_mailbox.py::test_a_held_reply_survives_the_cursor_of_an_answer_that_did_not_carry_it": MAILBOX,
    "tests/test_mailbox.py::test_with_two_voice_clients_a_reply_is_repeated_never_lost": MAILBOX,
    "tests/test_mailbox_sessions.py::test_waiting_on_a_session_brings_its_unheard_replies_and_no_one_else_s": MAILBOX,
    "tests/test_mailbox_sessions.py::test_a_reply_a_wait_handed_over_is_confirmed_by_its_number": MAILBOX,
    "tests/test_mailbox_sessions.py::test_asking_a_session_brings_its_unheard_replies": MAILBOX,
    "tests/test_mailbox_sessions.py::test_a_recap_brings_the_session_s_unheard_replies": MAILBOX,
    "tests/test_mailbox_sessions.py::test_an_ack_on_a_session_tool_marks_its_replies_heard": MAILBOX,
    "tests/test_mailbox_sessions.py::test_the_other_session_tools_take_an_ack_too": MAILBOX,
    "tests/test_mailbox_sessions.py::test_an_ack_with_an_unknown_or_read_id_is_ignored": MAILBOX,
    "tests/test_mailbox_sessions.py::test_an_ack_marks_only_the_replies_it_names": MAILBOX,
    "tests/test_mailbox_sessions.py::test_a_reply_from_a_session_under_an_older_name_still_reaches_whats_new": MAILBOX,
    "tests/test_mailbox_sessions.py::test_an_ack_on_one_sessions_tool_confirms_a_reply_from_any_session": MAILBOX,
    "tests/test_plugin_skill.py::test_no_file_links_to_the_old_skill_after_the_move": OLD_SKILL,
    "tests/test_review_prep.py::test_terms_are_counted_never_shown": NO_GREP,
    "tests/test_stalled_bridge.py::test_an_approval_for_an_unknown_session_does_not_silence_the_others": NO_BROKER,
    "tests/test_routing.py::test_a_home_folder_with_backslashes_is_read_as_it_is": POSIX_ONLY,
    "tests/test_ask.py::test_a_closed_bridge_record_never_stands_in_for_a_session_running_now": NO_BRIDGE_RECORDS,
    "tests/test_answers.py::test_the_voice_never_answers_a_box_a_terminal_sessions_hook_holds": NO_BROKER,
    "tests/test_mutate_own_rules.py::test_a_coloured_failure_line_is_still_attributed": POPEN_SUITE,
    "tests/test_refused_api.py::test_no_voice_tool_reaches_the_owner_s_yes": SAME_NAMES,
    "tests/test_local_port.py::test_the_local_port_is_8812_unless_set": LOCAL_PORT_OFF,
    ("tests/test_hook_trust.py::test_systemd_is_asked_with_an_environment_built_here_never_the_session_s"): NO_PATH_ENV,
    "tests/test_phone_hook_edges.py::test_the_hook_asks_the_bridge_on_its_port_and_prints_the_answer": HOOK_SOCKET,
    (
        "tests/test_permissions.py::test_a_session_can_never_answer_or_confirm_for_the_owner_through_the_connector"
    ): NO_BROKER,
    **{
        f"tests/test_ask_in_budget.py::test_{name}": REPEAT_ASKS
        for name in (
            "an_ask_whose_delivery_outlasts_the_callers_budget_is_answered_as_sending",
            "an_ask_repeated_while_the_first_still_works_sends_nothing",
            "an_ask_repeated_while_the_first_is_still_sending_is_not_sent_again",
            "an_ask_that_could_not_be_delivered_is_sent_again_when_asked_again",
            "an_ask_whose_delivery_fails_after_answering_sending_is_sent_again_when_asked_again",
            "an_ask_clears_the_record_of_asks_older_than_the_repeat_window",
            "a_different_ask_to_a_session_still_working_is_sent",
        )
    },
}
