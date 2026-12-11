"""sm-unit commands against the fake server, with a fake age."""

from __future__ import annotations

import hashlib
import os
import stat

import pytest
from conftest import TOKEN, two_recipients

from sm_unit import cli
from sm_unit.cli import main


@pytest.fixture
def run(server, fake_age):
    def _run(*argv: str) -> int:
        return main(list(argv), client_factory=server.client, age=fake_age)
    return _run


def _posted_secrets(server):
    return [r for r in server.state.requests if r.method == "POST" and r.path.endswith("/secrets")]


def _seed_secret(run, server, monkeypatch, code="SM-0001", data=b"k3y-bytes", label=None):
    monkeypatch.setattr("sys.stdin", _Stdin(data))
    args = ["secret", "put", code, "--kind", "mcu_key", "--stdin"]
    if label:
        args += ["--label", label]
    assert run(*args) == 0


class _Stdin:
    def __init__(self, data: bytes) -> None:
        import io
        self.buffer = io.BytesIO(data)


# -- recipients ------------------------------------------------------------


def test_recipients_lists_and_warns_below_two(run, server, capsys):
    server.state.recipients = two_recipients()[:1]
    assert run("recipients") == 0
    out = capsys.readouterr()
    assert "yk-main" in out.out
    assert "fewer than 2" in out.err


# -- secret put ------------------------------------------------------------


def test_put_refuses_fewer_than_two_recipients_and_uploads_nothing(run, server, capsys, monkeypatch):
    server.state.recipients = two_recipients()[:1]
    monkeypatch.setattr("sys.stdin", _Stdin(b"secret"))
    assert run("secret", "put", "SM-0001", "--kind", "mcu_key", "--stdin") == 1
    assert "at least 2" in capsys.readouterr().err
    assert _posted_secrets(server) == []


def test_put_encrypts_to_all_recipients_and_uploads_only_ciphertext(run, server, fake_age,
                                                                    monkeypatch):
    server.state.recipients = two_recipients()
    plaintext = b"\x00\x01super-secret-mcu-key"
    _seed_secret(run, server, monkeypatch, data=plaintext, label="aes")
    (req,) = _posted_secrets(server)
    assert req.path == "/api/units/by-code/SM-0001/secrets"
    assert req.body["recipient_ids"] == ["r1", "r2"]
    assert req.body["kind"] == "mcu_key" and req.body["label"] == "aes"
    assert req.body["ciphertext"].startswith("-----BEGIN AGE ENCRYPTED FILE-----")
    assert fake_age.encrypt_calls == [sorted(r["age_recipient"] for r in two_recipients())]
    for r in server.state.requests:  # plaintext in no request at all
        assert b"super-secret" not in repr(r.body).encode()


def test_put_generate_uses_token_bytes_and_writes_0600(run, server, tmp_path, monkeypatch):
    server.state.recipients = two_recipients()
    monkeypatch.setattr(cli._secrets, "token_bytes", lambda n: b"G" * n)
    out = tmp_path / "key.bin"
    assert run("secret", "put", "SM-0001", "--kind", "mcu_key", "--generate", "16",
               "-o", str(out)) == 0
    assert out.read_bytes() == b"G" * 16
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert _posted_secrets(server)


def test_put_generate_bounds(run, server, capsys):
    server.state.recipients = two_recipients()
    assert run("secret", "put", "SM-0001", "--kind", "k", "--generate", "0") == 1
    assert _posted_secrets(server) == []


def test_put_output_requires_generate(run, server, tmp_path, capsys):
    server.state.recipients = two_recipients()
    src = tmp_path / "in"
    src.write_bytes(b"x")
    assert run("secret", "put", "SM-1", "--kind", "k", "--file", str(src), "-o", "x") == 1
    assert "only for --generate" in capsys.readouterr().err


def test_put_refuses_empty_secret(run, server, monkeypatch, capsys):
    server.state.recipients = two_recipients()
    monkeypatch.setattr("sys.stdin", _Stdin(b""))
    assert run("secret", "put", "SM-1", "--kind", "k", "--stdin") == 1
    assert "empty" in capsys.readouterr().err


def test_put_file_never_echoes_plaintext_on_error(run, server, tmp_path, capsys):
    server.state.recipients = two_recipients()
    server.state.error = (500, {"data": None, "status": {"message": "boom"}})
    src = tmp_path / "k"
    src.write_bytes(b"PLAINTEXT-MARKER")
    assert run("secret", "put", "SM-1", "--kind", "k", "--file", str(src)) == 1
    out = capsys.readouterr()
    assert "PLAINTEXT-MARKER" not in out.out + out.err
    assert TOKEN not in out.out + out.err


# -- secret list / get -----------------------------------------------------


def test_list_shows_current_and_superseded(run, server, monkeypatch, capsys):
    server.state.recipients = two_recipients()
    _seed_secret(run, server, monkeypatch, data=b"v1")
    _seed_secret(run, server, monkeypatch, data=b"v2")
    capsys.readouterr()
    assert run("secret", "list", "SM-0001") == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 2
    assert "superseded" in lines[0] and lines[1].endswith("current")
    assert "yk-main,yk-backup" in lines[1]


def test_get_decrypts_current_version_to_0600_file(run, server, fake_age, tmp_path, monkeypatch):
    server.state.recipients = two_recipients()
    _seed_secret(run, server, monkeypatch, data=b"old")
    _seed_secret(run, server, monkeypatch, data=b"new")
    ident = tmp_path / "ids.txt"
    out = tmp_path / "key.bin"
    assert run("--identity", str(ident), "secret", "get", "SM-0001", "--kind", "mcu_key",
               "-o", str(out)) == 0
    assert out.read_bytes() == b"new"
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert fake_age.decrypt_identities == [str(ident)]


def test_get_refuses_to_overwrite_without_force(run, server, tmp_path, monkeypatch, capsys):
    server.state.recipients = two_recipients()
    _seed_secret(run, server, monkeypatch, data=b"abc")
    out = tmp_path / "key.bin"
    out.write_bytes(b"existing")
    os.chmod(out, 0o644)
    assert run("secret", "get", "SM-0001", "--kind", "mcu_key", "-o", str(out)) == 1
    assert out.read_bytes() == b"existing"
    assert run("secret", "get", "SM-0001", "--kind", "mcu_key", "-o", str(out), "--force") == 0
    assert out.read_bytes() == b"abc"
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_get_refuses_raw_bytes_to_a_terminal_but_prints_hex(run, server, monkeypatch, capsys):
    server.state.recipients = two_recipients()
    _seed_secret(run, server, monkeypatch, data=b"\x01\x02")
    capsys.readouterr()
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert run("secret", "get", "SM-0001", "--kind", "mcu_key") == 1
    assert "terminal" in capsys.readouterr().err
    assert run("secret", "get", "SM-0001", "--kind", "mcu_key", "--hex") == 0
    assert capsys.readouterr().out.strip() == "0102"


def test_get_raw_to_a_pipe(run, server, monkeypatch, capsysbinary):
    server.state.recipients = two_recipients()
    _seed_secret(run, server, monkeypatch, data=b"\xffraw")
    capsysbinary.readouterr()
    assert run("secret", "get", "SM-0001", "--kind", "mcu_key") == 0
    assert capsysbinary.readouterr().out == b"\xffraw"


def test_get_ambiguous_labels_need_label(run, server, monkeypatch, capsys, tmp_path):
    server.state.recipients = two_recipients()
    _seed_secret(run, server, monkeypatch, data=b"a", label="flash")
    _seed_secret(run, server, monkeypatch, data=b"b", label="debug")
    assert run("secret", "get", "SM-0001", "--kind", "mcu_key", "--hex") == 1
    assert "--label" in capsys.readouterr().err
    assert run("secret", "get", "SM-0001", "--kind", "mcu_key", "--label", "debug", "--hex") == 0
    assert capsys.readouterr().out.strip() == b"b".hex()


def test_get_missing_kind(run, server, capsys):
    assert run("secret", "get", "SM-0001", "--kind", "mcu_key", "--hex") == 1
    assert "no current 'mcu_key'" in capsys.readouterr().err


# -- rewrap ----------------------------------------------------------------


def test_rewrap_reencrypts_only_secrets_with_a_stale_recipient_set(run, server, fake_age,
                                                                  monkeypatch, capsys, trusted):
    server.state.recipients = two_recipients()
    _seed_secret(run, server, monkeypatch, data=b"keep", label="a")
    _seed_secret(run, server, monkeypatch, data=b"move", label="b")
    third = {"id": "r3", "name": "yk-new", "age_recipient": "age1yubikey1qnewnewnew"}
    server.state.recipients.append(third)
    trusted(third["age_recipient"])
    # pretend secret "a" was already written to all three
    server.state.secrets["SM-0001"][0]["recipients"] = [{"id": i} for i in ("r1", "r2", "r3")]
    before = len(_posted_secrets(server))

    assert run("rewrap", "--unit", "SM-0001", "--dry-run") == 0
    assert len(_posted_secrets(server)) == before
    assert "would rewrap SM-0001 mcu_key/b" in capsys.readouterr().out

    assert run("rewrap", "--unit", "SM-0001") == 0
    new = _posted_secrets(server)[before:]
    assert len(new) == 1
    assert new[0].body["label"] == "b" and new[0].body["recipient_ids"] == ["r1", "r2", "r3"]
    rows = server.state.secrets["SM-0001"]
    current = [r for r in rows if not r["superseded_at"]]
    assert {r["label"] for r in current} == {"a", "b"}
    assert fake_age.decrypt(next(r for r in current if r["label"] == "b")["ciphertext"],
                            None) == b"move"


def test_rewrap_without_unit_walks_every_unit(run, server, monkeypatch, capsys, trusted):
    server.state.recipients = two_recipients()
    for code in ("U1", "U2", "U3"):
        server.state.units[code] = {"code": code}
        _seed_secret(run, server, monkeypatch, code=code, data=code.encode())
    server.state.recipients.append(
        {"id": "r3", "name": "yk-new", "age_recipient": "age1yubikey1qnewnewnew"})
    trusted("age1yubikey1qnewnewnew")
    assert run("rewrap") == 0
    assert "3 secret(s) rewrapped across 3 unit(s)" in capsys.readouterr().err


# -- trusted recipients ------------------------------------------------------

_INTRUDER = {"id": "r9", "name": "YubiKey backup 2", "age_recipient": "age1attackerkeyattacker"}


def test_put_refuses_a_recipient_the_server_added_and_names_it(run, server, fake_age,
                                                             monkeypatch, capsys):
    server.state.recipients = [*two_recipients(), _INTRUDER]
    monkeypatch.setattr("sys.stdin", _Stdin(b"mcu key"))
    assert run("secret", "put", "SM-0001", "--kind", "mcu_key", "--stdin") == 1
    err = capsys.readouterr().err
    assert "not trusted" in err and "YubiKey backup 2 (age1attackerkeyattacker)" in err
    assert _posted_secrets(server) == [] and fake_age.encrypt_calls == []


def test_put_refuses_without_a_trusted_list(run, server, fake_age, monkeypatch, capsys, trusted):
    trusted()  # no file
    server.state.recipients = two_recipients()
    monkeypatch.setattr("sys.stdin", _Stdin(b"mcu key"))
    assert run("secret", "put", "SM-0001", "--kind", "mcu_key", "--stdin") == 1
    assert "recipients --trust" in capsys.readouterr().err
    assert fake_age.encrypt_calls == []


def test_recipients_trust_writes_the_list_put_then_works(run, server, monkeypatch, capsys,
                                                       trusted, tmp_path):
    trusted()
    server.state.recipients = two_recipients()
    assert run("recipients") == 0
    assert "no trusted recipient list" in capsys.readouterr().err
    assert run("recipients", "--trust") == 0
    saved = (tmp_path / "trusted-recipients.txt").read_text()
    assert all(r["age_recipient"] in saved for r in two_recipients())
    _seed_secret(run, server, monkeypatch)
    server.state.recipients.append(_INTRUDER)
    assert run("recipients") == 0
    out = capsys.readouterr()
    assert "age1attackerkeyattacker\tUNTRUSTED" in out.out and "not in" in out.err


def test_rewrap_shows_the_full_target_set_and_refuses_an_untrusted_key(
        run, server, monkeypatch, capsys, fake_age):
    server.state.recipients = two_recipients()
    _seed_secret(run, server, monkeypatch)
    server.state.recipients.append(_INTRUDER)
    before = len(_posted_secrets(server))
    capsys.readouterr()
    assert run("rewrap", "--unit", "SM-0001", "--dry-run") == 0
    out = capsys.readouterr()
    assert "YubiKey backup 2 (age1attackerkeyattacker)  UNTRUSTED" in out.err
    assert "yk-main (age1yubikey1qmainmainmain)" in out.err
    assert "-> yk-main,yk-backup,YubiKey backup 2" in out.out
    assert run("rewrap", "--unit", "SM-0001") == 1
    assert "not trusted" in capsys.readouterr().err
    assert len(_posted_secrets(server)) == before and fake_age.decrypt_identities == []


# -- events ----------------------------------------------------------------


def test_fw_event_with_image_hash_and_station_env(run, server, tmp_path, monkeypatch):
    img = tmp_path / "fw.bin"
    img.write_bytes(b"firmware")
    monkeypatch.setenv("SM_UNIT_STATION", "bench-1")
    assert run("fw", "SM-0001", "--version", "1.2.3", "--image", str(img),
               "--idempotency-key", "flash-42") == 0
    code, ev = server.state.events[-1]
    assert code == "SM-0001"
    assert ev == {
        "kind": "fw_flashed",
        "payload": {"fw_version": "1.2.3",
                    "fw_image_sha256": hashlib.sha256(b"firmware").hexdigest()},
        "station": "bench-1",
        "idempotency_key": "flash-42",
    }


def test_fw_rejects_bad_sha(run, server, capsys):
    assert run("fw", "SM-0001", "--version", "1", "--sha256", "xyz") == 1
    assert server.state.events == []


def test_test_event_uploads_the_report_then_names_it(run, server, tmp_path):
    rep = tmp_path / "report.pdf"
    rep.write_bytes(b"%PDF-1.7\nall good\n")
    assert run("test", "SM-0001", "--result", "pass", "--name", "functional v3",
               "--summary", "42/42", "--report", str(rep),
               "--occurred-at", "2026-12-11T08:00:00Z") == 0
    (upload,) = server.state.attachments
    assert upload["code"] == "SM-0001"
    assert b'name="file"; filename="report.pdf"' in upload["body"]
    assert b"%PDF-1.7\nall good\n" in upload["body"]
    assert b'name="file_type"\r\n\r\ntest_report' in upload["body"]
    assert b"Content-Type: application/pdf" in upload["body"]
    _, ev = server.state.events[-1]
    assert ev["kind"] == "test_result" and ev["occurred_at"] == "2026-12-11T08:00:00Z"
    assert ev["payload"] == {"result": "pass", "name": "functional v3", "summary": "42/42",
                             "attachment_id": upload["id"]}
    assert ev["idempotency_key"].startswith("sm-unit-")


def test_test_report_must_be_a_file_the_server_takes(run, server, tmp_path, capsys):
    rep = tmp_path / "log.txt"
    rep.write_text("plain text log\n")
    assert run("test", "SM-0001", "--result", "fail", "--name", "t", "--report", str(rep)) == 1
    assert "PDF, PNG, JPEG or WebP" in capsys.readouterr().err
    assert server.state.attachments == [] and server.state.events == []


def test_test_event_requires_a_name(run, server):
    with pytest.raises(SystemExit):
        run("test", "SM-0001", "--result", "pass")
    assert server.state.events == []


def test_failed_flash_and_tool(run, server):
    assert run("fw", "SM-0001", "--version", "2.0", "--tool", "nrfjprog 10.24", "--failed") == 0
    _, ev = server.state.events[-1]
    assert ev["payload"] == {"fw_version": "2.0", "tool": "nrfjprog 10.24", "result": "fail"}


def test_state_event_validates_state(run, server, capsys):
    assert run("state", "SM-0001", "tested", "--note", "bench") == 0
    _, ev = server.state.events[-1]
    key = ev.pop("idempotency_key")
    assert key.startswith("sm-unit-") and key in capsys.readouterr().err
    assert ev == {"kind": "state_changed", "payload": {"to": "tested"}, "comment": "bench"}
    with pytest.raises(SystemExit):
        run("state", "SM-0001", "exploded")


# -- show / auth -----------------------------------------------------------


def test_show_prints_unit(run, server, capsys):
    server.state.units["SM-0001"] = {
        "code": "SM-0001", "kind": "board", "state": "flashed", "fw_version": "1.2.3",
        "part": {"id": "p1", "name": "Main board"},
        "identifiers": [{"kind": "mcu_uid", "value": "0xABCDEF"}],
        "children": [{"code": "SM-0002", "kind": "sim", "state": "installed"}],
    }
    assert run("show", "SM-0001") == 0
    out = capsys.readouterr().out
    assert "flashed" in out and "Main board" in out
    assert "mcu_uid=0xABCDEF" in out and "SM-0002 (sim, installed)" in out


def test_show_not_found(run, capsys):
    assert run("show", "NOPE") == 1
    assert "HTTP 404" in capsys.readouterr().err


def test_bad_token_error_never_prints_token(server, fake_age, capsys):
    from sm_unit.api import Client

    def factory():
        return Client(server.url, "wrong-token-DO-NOT-PRINT")

    assert main(["recipients"], client_factory=factory, age=fake_age) == 1
    out = capsys.readouterr()
    assert "HTTP 401" in out.err
    assert "wrong-token-DO-NOT-PRINT" not in out.out + out.err


def test_identity_flag_after_the_subcommand_and_env(run, server, fake_age, tmp_path, monkeypatch):
    server.state.recipients = two_recipients()
    _seed_secret(run, server, monkeypatch, data=b"x")
    assert run("secret", "get", "SM-0001", "--kind", "mcu_key", "--hex",
               "--identity", str(tmp_path / "sub.txt")) == 0
    monkeypatch.setenv("SM_UNIT_IDENTITY", str(tmp_path / "env.txt"))
    assert run("secret", "get", "SM-0001", "--kind", "mcu_key", "--hex") == 0
    assert fake_age.decrypt_identities == [str(tmp_path / "sub.txt"), str(tmp_path / "env.txt")]


def test_a_server_supplied_name_cannot_forge_output_or_a_trusted_key(
        run, server, capsys, trusted, tmp_path):
    """Names come from the server. A newline in one must not become a
    second row on screen or a second key in the trust file, and an escape
    sequence must not reach the terminal."""
    trusted()
    hostile = "yk\nage1attackerkeyattacker  # looks reviewed\x1b[2K"
    server.state.recipients = two_recipients()
    server.state.recipients[1]["name"] = hostile

    assert run("recipients") == 0
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 2 and "\x1b" not in out
    assert "yk\\nage1attackerkeyattacker" in out and "\\x1b[2K" in out

    assert run("recipients", "--trust") == 0
    saved = (tmp_path / "trusted-recipients.txt").read_text().splitlines()
    assert len(saved) == 3  # the header comment and one line per recipient
    assert not any(line.startswith("age1attacker") for line in saved)


def test_trust_refuses_a_recipient_for_an_unlisted_plugin(run, server, capsys, trusted, tmp_path):
    trusted()
    server.state.recipients = two_recipients()
    server.state.recipients.append(
        {"id": "r9", "name": "x", "age_recipient": "age1evil1qqqqqqqqqq"})

    assert run("recipients", "--trust") == 1
    assert "age plugin 'evil'" in capsys.readouterr().err
    assert not (tmp_path / "trusted-recipients.txt").exists()
