"""The `sm-unit` CLI (tools/sm_unit) against the REAL units routes.

The CLI's own suite runs against a fake server that implements the
contract as the CLI reads it. This file closes the loop: it runs the CLI's
commands unchanged, with its urllib ``Request`` objects handed to the
FastAPI app instead of a socket, so a route, field name or payload shape
that drifts on either side fails here.

Age is faked (base64 in the armour frame): the server cannot tell real
ciphertext from any other well-formed armoured file, which is the point of
the secrets model, and the real ``age`` round trip is covered by the CLI's
own `test_age.py`.
"""

from __future__ import annotations

import base64
import io
import sys
import urllib.error
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests._factories import signup_user
from tests.test_unit_secrets import age_recipient, armour

_TOOLS = Path(__file__).resolve().parents[2] / "tools" / "sm_unit"
if not (_TOOLS / "sm_unit").is_dir():
    # The dev container mounts backend/ only; CI and a host checkout have tools/.
    pytest.skip("tools/sm_unit is not in this checkout", allow_module_level=True)
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

from sm_unit import cli as sm_cli  # noqa: E402
from sm_unit.agecrypt import Age  # noqa: E402
from sm_unit.api import Client  # noqa: E402

_PDF = b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


class _Resp:
    def __init__(self, content: bytes) -> None:
        self._content = content

    def read(self) -> bytes:
        return self._content

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class _AppOpener:
    """Stands in for the CLI's urllib opener: the CLI's exact request
    (method, path, headers, body bytes) goes to the app."""

    def __init__(self) -> None:
        self._http = TestClient(app)  # no cookies: the bearer token is the only credential
        self.calls: list[tuple[str, str, int]] = []

    def open(self, req, timeout=None):  # noqa: A003 - urllib's name
        url = urlsplit(req.full_url)
        target = url.path + (f"?{url.query}" if url.query else "")
        r = self._http.request(
            req.get_method(), target, content=req.data, headers=dict(req.header_items())
        )
        self.calls.append((req.get_method(), url.path, r.status_code))
        if r.status_code >= 400:
            raise urllib.error.HTTPError(
                req.full_url, r.status_code, r.reason_phrase, r.headers, io.BytesIO(r.content)
            )
        return _Resp(r.content)


class _FakeAge(Age):
    def __init__(self) -> None:
        super().__init__("age")

    def encrypt(self, plaintext: bytes, recipients: list[str]) -> str:
        # A real age v1 header (one X25519 stanza per key, as `age -r` writes
        # for native recipients) so the server's header check sees what it
        # would see from the real binary; the "payload" is the reversed bytes.
        assert len(set(recipients)) >= 2
        stanzas = [f"X25519 {_b64nopad(r.encode()[:32])}" for r in recipients]
        return age_file_with_payload(stanzas, plaintext[::-1])

    def decrypt(self, ciphertext: str, identity_file) -> bytes:
        lines = ciphertext.strip().splitlines()
        raw = base64.b64decode("".join(lines[1:-1]))
        mac_line_end = raw.index(b"\n", raw.index(b"\n--- ") + 1)
        return raw[mac_line_end + 1 :][::-1]


def _b64nopad(raw: bytes) -> str:
    return base64.b64encode(raw).decode().rstrip("=")


def age_file_with_payload(stanzas: list[str], payload: bytes) -> str:
    header = "age-encryption.org/v1\n" + "".join(
        f"-> {line}\n{_b64nopad(b'k' * 32)}\n" for line in stanzas
    )
    header += f"--- {_b64nopad(b'm' * 32)}\n"
    return armour(header.encode() + payload)


def _token(owner: TestClient, scope: str) -> str:
    r = owner.post("/api/tokens", json={"label": f"sm-unit {scope}", "scope": scope})
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]["token"]


def _cli(token: str) -> tuple[Client, _AppOpener]:
    client = Client("http://127.0.0.1", token)
    opener = _AppOpener()
    client._opener = opener  # noqa: SLF001 - the seam this test exists for
    return client, opener


def _run(client: Client, *argv: str) -> int:
    return sm_cli.main(list(argv), client_factory=lambda: client, age=_FakeAge())


@pytest.fixture(autouse=True)
def _trust_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SM_UNIT_RECIPIENTS", str(tmp_path / "trusted-recipients.txt"))


@pytest.fixture
def owner(db) -> TestClient:
    c = TestClient(app)
    signup_user(c)
    return c


def _unit(owner: TestClient) -> dict:
    part = owner.post("/api/parts", json={"name": "Controller", "part_type": "local"})
    assert part.status_code == 201, part.text
    r = owner.post("/api/units", json={"part_id": part.json()["data"]["id"], "kind": "board"})
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _recipient(owner: TestClient, name: str) -> str:
    r = owner.post("/api/secret-recipients", json={"name": name, "age_recipient": age_recipient()})
    assert r.status_code == 201, r.text
    return r.json()["data"]["id"]


def test_secret_put_get_list_and_rewrap_round_trip(owner, tmp_path, capsys):
    unit = _unit(owner)
    code = unit["code"]
    _recipient(owner, "YubiKey A")
    _recipient(owner, "YubiKey B")
    token = _token(owner, "secrets")
    client, opener = _cli(token)

    key = tmp_path / "mcu.key"
    key.write_bytes(b"\x01\x02secret-key-material\xff")
    # Nothing is trusted on this machine yet: put refuses, --trust records the list.
    assert _run(client, "secret", "put", code, "--kind", "mcu_key", "--file", str(key)) == 1
    assert _run(client, "recipients", "--trust") == 0
    assert _run(client, "secret", "put", code, "--kind", "mcu_key", "--file", str(key)) == 0
    assert _run(client, "recipients") == 0
    assert _run(client, "secret", "list", code) == 0
    capsys.readouterr()
    assert _run(client, "secret", "get", code, "--kind", "mcu_key", "--hex") == 0
    assert capsys.readouterr().out.strip() == key.read_bytes().hex()

    # A third key joins: refused until trusted here, then rewrap re-encrypts
    # to all three and supersedes. The token cannot add the key itself.
    _recipient(owner, "YubiKey C")
    assert _run(client, "rewrap", "--dry-run") == 0
    out = capsys.readouterr()
    assert "would rewrap" in out.out and "YubiKey C (age1" in out.err and "UNTRUSTED" in out.err
    assert _run(client, "rewrap") == 1
    assert "not trusted" in capsys.readouterr().err
    assert _run(client, "recipients", "--trust") == 0
    assert _run(client, "rewrap") == 0
    assert "rewrapped" in capsys.readouterr().out
    rows = owner.get(f"/api/units/{unit['id']}/secrets").json()["data"]
    current = [r for r in rows if r["current"]]
    assert len(rows) == 2 and len(current) == 1
    assert len(current[0]["recipients"]) == 3
    assert _run(client, "secret", "get", code, "--kind", "mcu_key", "--hex") == 0
    assert capsys.readouterr().out.strip() == key.read_bytes().hex()
    assert all(status < 400 for _m, _p, status in opener.calls), opener.calls
    r = opener._http.post(  # noqa: SLF001 - the CLI's own bearer token, no cookie
        "/api/secret-recipients",
        json={"name": "intruder", "age_recipient": age_recipient()},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 403, r.text


@pytest.mark.parametrize("scope", ["full", "station"])
def test_bench_commands_land_as_unit_events(owner, tmp_path, scope, capsys):
    unit = _unit(owner)
    code = unit["code"]
    client, opener = _cli(_token(owner, scope))
    image = tmp_path / "fw.bin"
    image.write_bytes(b"firmware image")
    report = tmp_path / "report.pdf"
    report.write_bytes(_PDF)

    assert _run(client, "fw", code, "--version", "1.4.0", "--image", str(image),
                "--tool", "nrfjprog", "--station", "bench-1",
                "--idempotency-key", "flash-1") == 0
    # The same key again is a replay, not a second flash.
    assert _run(client, "fw", code, "--version", "1.4.0", "--image", str(image),
                "--idempotency-key", "flash-1") == 0
    assert "already recorded" in capsys.readouterr().err
    assert _run(client, "fw", code, "--version", "1.5.0-rc", "--failed") == 0
    assert _run(client, "test", code, "--result", "pass", "--name", "functional",
                "--summary", "all 42 checks", "--report", str(report)) == 0
    assert _run(client, "state", code, "tested", "--note", "passed on bench-1") == 0
    assert _run(client, "show", code) == 0
    assert all(status < 400 for _m, _p, status in opener.calls), opener.calls

    detail = owner.get(f"/api/units/{unit['id']}").json()["data"]
    assert detail["state"] == "tested"
    assert detail["fw_version"] == "1.4.0"  # the failed flash changed nothing
    events = owner.get(f"/api/units/{unit['id']}/events").json()["data"]
    kinds = [e["kind"] for e in events]
    assert kinds == ["created", "fw_flashed", "fw_flashed", "test_result", "state_changed"]
    flash = events[1]
    assert flash["station"] == "bench-1"
    assert flash["payload"]["tool"] == "nrfjprog"
    test = events[3]["payload"]
    assert test["name"] == "functional" and test["result"] == "pass"
    attachments = owner.get(f"/api/attachments/by-object/unit/{unit['id']}")
    assert attachments.status_code == 200, attachments.text
    (stored,) = attachments.json()["data"]
    assert stored["id"] == test["attachment_id"]
    assert stored["mime_type"] == "application/pdf"
    assert events[4]["payload"]["to"] == "tested"


def test_a_station_token_cannot_reach_secrets(owner, tmp_path, capsys):
    unit = _unit(owner)
    _recipient(owner, "YubiKey A")
    _recipient(owner, "YubiKey B")
    client, _opener = _cli(_token(owner, "station"))
    key = tmp_path / "k"
    key.write_bytes(b"k")
    assert _run(client, "secret", "put", unit["code"], "--kind", "mcu_key",
                "--file", str(key)) == 1
    assert "HTTP 403" in capsys.readouterr().err
    assert owner.get(f"/api/units/{unit['id']}/secrets").json()["data"] == []


def test_a_full_token_cannot_store_or_fetch_secrets(owner, tmp_path, capsys):
    """sm-unit's secret commands need a token minted with the secrets scope."""
    unit = _unit(owner)
    _recipient(owner, "YubiKey A")
    _recipient(owner, "YubiKey B")
    client, _opener = _cli(_token(owner, "full"))
    key = tmp_path / "k"
    key.write_bytes(b"k")
    assert _run(client, "recipients", "--trust") == 0
    capsys.readouterr()
    assert _run(client, "secret", "put", unit["code"], "--kind", "mcu_key",
                "--file", str(key)) == 1
    assert "HTTP 403" in capsys.readouterr().err
    assert owner.get(f"/api/units/{unit['id']}/secrets").json()["data"] == []
