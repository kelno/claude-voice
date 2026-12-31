"""The groups of upstream's features the fork's owner keeps off, for tests of what the fork offers.

They are off in the owner's settings file, not in the code (UPSTREAM.md, "Upstream features, and how
they're set here"), so a bridge a test builds has them on, as upstream's tests expect.
"""

from claude_voice import config

OFF = frozenset({"chosen_session", "mailbox", "org", "plugins", "questions", "refused"})  # `org` takes `roles` with it


def settings() -> config.Config:
    return config.Config(config.Repos(), config.Paths(None, None, None, None), None, features_off=OFF)
