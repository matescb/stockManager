"""Encrypt and decrypt with the ``age`` binary over stdin/stdout pipes.

Plaintext only ever travels through a pipe into or out of ``age``: it is
never written to a temporary file and never put on a command line. The
recipients (public keys) do go on the command line; they are not secret.

YubiKey recipients (``age1yubikey1…``) and identities
(``AGE-PLUGIN-YUBIKEY-1…``) need ``age-plugin-yubikey`` on ``PATH``;
``age`` finds plugins by name, so a missing plugin is checked for here
and reported by name instead of as ``age``'s generic failure.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from .api import CliError

AGE_TIMEOUT_S = 120  # long enough for a YubiKey PIN prompt and a touch
MIN_RECIPIENTS = 2
_ARMOR_HEADER = "-----BEGIN AGE ENCRYPTED FILE-----"

# What a recipient handed to ``age --recipient`` may look like: a
# lowercase ``age1…`` string of letters, digits and ``-`` and nothing
# else (no whitespace, no control characters, no ssh keys). ``age`` turns
# ``age1<name>1…`` into "run the program ``age-plugin-<name>`` from PATH",
# so the name is checked against an allow-list rather than taken from
# whoever supplied the string (ultimately: the server's recipient list).
_RECIPIENT_RE = re.compile(r"age1[0-9a-z][0-9a-z-]{2,500}")
DEFAULT_PLUGINS = frozenset({"yubikey"})
PLUGINS_ENV = "SM_UNIT_AGE_PLUGINS"


def allowed_plugins(env: dict[str, str] | None = None) -> frozenset[str]:
    """Plugin names recipients may use: ``yubikey``, plus any names the
    user lists (comma-separated) in ``SM_UNIT_AGE_PLUGINS``."""
    raw = (os.environ if env is None else env).get(PLUGINS_ENV, "")
    extra = {name.strip().lower() for name in raw.split(",") if name.strip()}
    return DEFAULT_PLUGINS | frozenset(extra)


def check_recipient(recipient: str, env: dict[str, str] | None = None) -> str | None:
    """Refuse a malformed recipient or one naming a plugin off the
    allow-list; return its plugin name (None for a native key)."""
    if not _RECIPIENT_RE.fullmatch(recipient):
        raise CliError(
            "refusing a recipient that is not a lowercase age1… public key "
            f"({recipient[:24]!r}…)"
        )
    plugin = _plugin_for_recipient(recipient)
    if plugin and plugin not in allowed_plugins(env):
        raise CliError(
            f"refusing a recipient for the age plugin '{plugin}': only "
            f"{', '.join(sorted(allowed_plugins(env)))} may be used. Add the name to "
            f"{PLUGINS_ENV} if you really use that plugin."
        )
    return plugin


def _plugin_for_recipient(recipient: str) -> str | None:
    """``age1yubikey1qx…`` -> ``yubikey``; native ``age1…`` / ssh keys -> None.

    A Bech32 string's human-readable part ends at its LAST ``1`` (the data
    alphabet has no ``1``), so ``age1<name>`` is a plugin recipient.
    """
    if not recipient.startswith("age1"):
        return None
    hrp = recipient.rsplit("1", 1)[0].lower()
    return hrp[len("age1"):] or None


def _plugins_for_identity_file(path: Path) -> set[str]:
    names: set[str] = set()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise CliError(f"cannot read identity file {path}: {exc.strerror}") from None
    for line in lines:
        line = line.strip()
        if line.startswith("AGE-PLUGIN-"):
            hrp = line.rsplit("1", 1)[0]
            names.add(hrp[len("AGE-PLUGIN-"):].lower())
    return names


class Age:
    """Thin wrapper over the ``age`` executable."""

    def __init__(self, binary: str | None = None) -> None:
        self._binary = binary or os.environ.get("SM_UNIT_AGE") or "age"

    def _exe(self) -> str:
        found = shutil.which(self._binary)
        if not found:
            raise CliError(
                f"'{self._binary}' not found. Install age (https://age-encryption.org, "
                "e.g. `apt install age` / `brew install age`) or set SM_UNIT_AGE."
            )
        return found

    @staticmethod
    def _require_plugin(name: str) -> None:
        exe = f"age-plugin-{name}"
        if not shutil.which(exe):
            raise CliError(
                f"'{exe}' not found on PATH; it is needed for {name} keys. "
                "Install it (see tools/sm_unit/README.md, 'YubiKey setup')."
            )

    def _run(self, args: list[str], stdin: bytes, what: str) -> bytes:
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [self._exe(), *args],
                input=stdin,
                stdout=subprocess.PIPE,
                # stderr is inherited: age and the YubiKey plugin print their
                # "touch your key" prompts and their errors there, and the
                # user has to see them. It never carries the plaintext.
                timeout=AGE_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise CliError(f"age {what} timed out after {AGE_TIMEOUT_S}s (YubiKey not touched?)") from None
        if proc.returncode != 0:
            raise CliError(f"age {what} failed (exit {proc.returncode}); see age's message above")
        return proc.stdout

    def encrypt(self, plaintext: bytes, recipients: list[str]) -> str:
        """ASCII-armored age file for ``recipients``; refuses fewer than two."""
        unique = sorted(set(recipients))
        if len(unique) < MIN_RECIPIENTS:
            raise CliError(
                f"refusing to encrypt to {len(unique)} recipient(s); at least {MIN_RECIPIENTS} "
                "are required so losing one YubiKey does not lose the secret"
            )
        args = ["--encrypt", "--armor"]
        for r in unique:
            plugin = check_recipient(r)
            if plugin:
                self._require_plugin(plugin)
            args += ["--recipient", r]
        out = self._run(args, plaintext, "encrypt").decode("ascii")
        if not out.startswith(_ARMOR_HEADER):
            raise CliError("age did not produce an armored file")
        return out

    def decrypt(self, ciphertext: str, identity_file: Path) -> bytes:
        if not identity_file.is_file():
            raise CliError(
                f"identity file {identity_file} does not exist; pass --identity or set "
                "SM_UNIT_IDENTITY (see tools/sm_unit/README.md)"
            )
        for plugin in sorted(_plugins_for_identity_file(identity_file)):
            self._require_plugin(plugin)
        return self._run(
            ["--decrypt", "--identity", str(identity_file)],
            ciphertext.encode("ascii"),
            "decrypt",
        )
