"""The age wrapper: plugin/binary checks, argv hygiene, real round trip."""

from __future__ import annotations

import shutil
import subprocess
import sys

import pytest
from conftest import two_recipients

from sm_unit import agecrypt
from sm_unit.agecrypt import Age, _plugin_for_recipient, check_recipient
from sm_unit.api import CliError
from sm_unit.cli import main

HAVE_AGE = shutil.which("age") is not None and shutil.which("age-keygen") is not None
needs_age = pytest.mark.skipif(not HAVE_AGE, reason="age / age-keygen not installed")


@pytest.mark.parametrize(
    ("recipient", "plugin"),
    [
        ("age1yubikey1q2w3e4r5t6y7u8", "yubikey"),
        ("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p", None),
        ("ssh-ed25519 AAAAC3Nza...", None),
    ],
)
def test_plugin_name_from_recipient(recipient, plugin):
    assert _plugin_for_recipient(recipient) == plugin


def test_missing_age_binary_is_named():
    with pytest.raises(CliError, match="not found. Install age"):
        Age("definitely-not-age-xyz").encrypt(b"x", ["age1aaa", "age1bbb"])


def test_missing_yubikey_plugin_is_named(monkeypatch):
    real_which = shutil.which
    monkeypatch.setattr(agecrypt.shutil, "which",
                        lambda name: None if name.startswith("age-plugin-") else real_which(name))
    monkeypatch.setattr(Age, "_exe", lambda self: "/bin/true")
    with pytest.raises(CliError, match="age-plugin-yubikey"):
        Age().encrypt(b"x", [r["age_recipient"] for r in two_recipients()])


def test_missing_plugin_for_identity_is_named(monkeypatch, tmp_path):
    ident = tmp_path / "ids.txt"
    ident.write_text("# serial 123\nAGE-PLUGIN-YUBIKEY-1QQQQQQ\n")
    monkeypatch.setattr(agecrypt.shutil, "which", lambda name: None)
    with pytest.raises(CliError, match="age-plugin-yubikey"):
        Age().decrypt("armored", ident)


def test_refuses_fewer_than_two_recipients():
    with pytest.raises(CliError, match="at least 2"):
        Age().encrypt(b"x", ["age1aaa", "age1aaa"])


def test_missing_identity_file_is_a_clear_error(tmp_path):
    with pytest.raises(CliError, match="identity file"):
        Age().decrypt("armored", tmp_path / "nope.txt")


def test_plaintext_goes_through_stdin_never_argv(monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"], seen["input"] = argv, kw["input"]
        return subprocess.CompletedProcess(argv, 0, stdout=b"-----BEGIN AGE ENCRYPTED FILE-----\n")

    monkeypatch.setattr(Age, "_exe", lambda self: "/usr/bin/age")
    monkeypatch.setattr(agecrypt.subprocess, "run", fake_run)
    Age().encrypt(b"PLAINTEXT-MARKER", ["age1aaa", "age1bbb"])
    assert seen["input"] == b"PLAINTEXT-MARKER"
    assert not any("PLAINTEXT-MARKER" in a for a in seen["argv"])
    assert seen["argv"][1:] == ["--encrypt", "--armor", "--recipient", "age1aaa",
                                "--recipient", "age1bbb"]


# -- real age, software keys (skipped when age is not installed) -----------


def _keygen(path):
    subprocess.run(["age-keygen", "-o", str(path)], check=True, capture_output=True)
    out = subprocess.run(["age-keygen", "-y", str(path)], check=True, capture_output=True)
    return out.stdout.decode().strip()


@pytest.fixture
def software_keys(tmp_path):
    keys = []
    for name in ("a", "b"):
        path = tmp_path / f"{name}.key"
        keys.append((path, _keygen(path)))
    return keys


@needs_age
def test_real_age_round_trip_either_key_decrypts(software_keys):
    plaintext = bytes(range(256))
    armored = Age().encrypt(plaintext, [pub for _, pub in software_keys])
    assert armored.startswith("-----BEGIN AGE ENCRYPTED FILE-----")
    for ident, _ in software_keys:
        assert Age().decrypt(armored, ident) == plaintext


@needs_age
def test_real_age_cli_put_then_get(server, software_keys, tmp_path, monkeypatch, trusted):
    server.state.recipients = [
        {"id": f"r{i}", "name": f"soft-{i}", "age_recipient": pub}
        for i, (_, pub) in enumerate(software_keys)
    ]
    trusted(*(pub for _, pub in software_keys))
    secret = b"\x00real-mcu-key\xff"
    monkeypatch.setattr(sys, "stdin", type("S", (), {"buffer": __import__("io").BytesIO(secret)}))
    assert main(["secret", "put", "SM-0001", "--kind", "mcu_key", "--stdin"],
                client_factory=server.client) == 0
    stored = server.state.secrets["SM-0001"][0]["ciphertext"]
    assert secret not in stored.encode()

    out = tmp_path / "key.bin"
    ident = software_keys[1][0]  # the "backup" key alone is enough
    assert main(["--identity", str(ident), "secret", "get", "SM-0001", "--kind", "mcu_key",
                 "-o", str(out)], client_factory=server.client) == 0
    assert out.read_bytes() == secret


@needs_age
def test_real_age_wrong_identity_fails_cleanly(software_keys, tmp_path, capsys):
    armored = Age().encrypt(b"x", [pub for _, pub in software_keys])
    stranger = tmp_path / "stranger.key"
    _keygen(stranger)
    with pytest.raises(CliError, match="age decrypt failed"):
        Age().decrypt(armored, stranger)


@pytest.mark.parametrize(
    "recipient",
    [
        "ssh-ed25519 AAAAC3Nza",
        "age1abc def",
        "AGE1ABCDEF",
        "age1abc\nage1attacker",
        "age1abc\x1b[2K",
        "-age1abcdef",
        "age1",
    ],
)
def test_a_malformed_recipient_is_refused(recipient):
    with pytest.raises(CliError, match="not a lowercase age1"):
        check_recipient(recipient)


def test_a_recipient_for_an_unlisted_plugin_is_refused():
    """`age1<name>1…` makes age run `age-plugin-<name>` from PATH; the
    name must not be the server's to choose."""
    with pytest.raises(CliError, match="age plugin 'evil'"):
        check_recipient("age1evil1qqqqqqqq", env={})


def test_yubikey_and_native_recipients_pass_and_the_env_extends_the_list():
    assert check_recipient("age1yubikey1q2w3e4r5t6y7u8", env={}) == "yubikey"
    assert check_recipient("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p", env={}) is None
    assert check_recipient("age1se1qqqqqqqq", env={"SM_UNIT_AGE_PLUGINS": "se, fido2-hmac"}) == "se"
