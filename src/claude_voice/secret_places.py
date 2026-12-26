"""The secret places upstream's list doesn't name, added to it in routing.py.

What belongs here: a file or folder that is there to hold what lets someone sign in as the owner or
open what they locked, such as a password, a key, a cookie or a token. A file that only mentions one
doesn't. What only one computer has goes in its setting instead (side_reading.PLACES_SETTING), and a
place upstream's own tables come to name leaves this list.
"""

#: Under the home folder, as routing.HOME_SECRETS writes them: `*` matches across folders.
UNDER_HOME = (
    # browsers and mail: saved passwords, cookies and sign-ins, anywhere in a profile
    ".mozilla/*",
    ".config/mozilla/*",
    ".config/chromium*",
    ".config/google-chrome*",
    ".config/BraveSoftware/*",
    ".config/microsoft-edge*",
    ".config/opera*",
    ".config/vivaldi*",
    ".thunderbird/*",
    ".config/thunderbird/*",
    # password stores
    ".local/share/kwalletd/*",
    ".password-store/*",
    ".pki/*",
    # developer tools and cloud accounts
    ".anthropic/*",
    ".claude.json*",
    ".android/adbkey",
    ".npmrc",
    ".pypirc",
    ".pgpass",
    ".kube/*",
    ".azure/*",
    ".config/gcloud/*",
    ".config/rclone/*",
    ".config/containers/auth.json",
    ".local/share/containers/storage/secrets/*",
)
#: File names, wherever they are, as routing.SECRET_NAMES writes them.
NAMES = (
    "Login Data*",
    "Cookies",
    "Cookies-journal",
    "cookies.sqlite*",
    "key3.db",
    "key4.db",
    "logins*.json",
    "*.kdbx*",
    "*.p12",
    "*.pfx",
    "*.ppk",
    "*.ovpn",
    "*.env",
    "*.keys",
    "private_key",
    "wallet.dat",
)
#: The system's own, from the root. A process's environment holds the settings it was started with.
SYSTEM = (
    "/run/secrets/*",
    "/run/secrets.d/*",
    "/run/user/*/secrets.d/*",
    "/run/credentials/*",
    "/run/keys/*",
    "/etc/shadow*",
    "/etc/ssh/*_key",
    "/proc/*/environ",
)
