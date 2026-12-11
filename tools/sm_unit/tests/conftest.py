"""Fake stockManager server implementing the sm-unit REST contract."""

from __future__ import annotations

import base64
import json
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from sm_unit.agecrypt import Age
from sm_unit.api import CliError, Client

TOKEN = "smt_test_SECRET_token_value_1234"


@dataclass
class Recorded:
    method: str
    path: str
    query: dict
    headers: dict
    body: Any


@dataclass
class FakeState:
    recipients: list[dict] = field(default_factory=list)
    secrets: dict[str, list[dict]] = field(default_factory=dict)
    events: list[tuple[str, dict]] = field(default_factory=list)
    units: dict[str, dict] = field(default_factory=dict)
    # None: one bare list, as the real GET /api/units answers. A number: the
    # {items, next_cursor} page shape, which the client also follows.
    unit_page_size: int | None = None
    attachments: list[dict] = field(default_factory=list)
    requests: list[Recorded] = field(default_factory=list)
    redirect_to: str | None = None
    error: tuple[int, dict] | None = None
    _seq: int = 0

    def next_id(self) -> str:
        self._seq += 1
        return f"id-{self._seq}"


# Routes match the RAW path so an encoded "/" inside a code stays one segment.
_SECRETS = re.compile(r"^/api/units/by-code/([^/]+)/secrets$")
_CIPHER = re.compile(r"^/api/units/by-code/([^/]+)/secrets/([^/]+)/ciphertext$")
_EVENTS = re.compile(r"^/api/units/by-code/([^/]+)/events$")
_ATTACH = re.compile(r"^/api/units/by-code/([^/]+)/attachments$")
_UNIT = re.compile(r"^/api/units/by-code/([^/]+)$")


def _make_handler(state: FakeState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # silence
            pass

        def _send(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _ok(self, data: Any, code: int = 200) -> None:
            self._send(code, {"data": data, "status": {"category": "ok", "message": "OK"}})

        def _fail(self, code: int, message: str) -> None:
            self._send(code, {"data": None, "status": {"category": "error", "message": message}})

        def _handle(self, method: str) -> None:
            parts = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            if (self.headers.get("Content-Type") or "").startswith("multipart/form-data"):
                body: Any = raw
            else:
                body = json.loads(raw) if raw else None
            state.requests.append(Recorded(method, parts.path, parse_qs(parts.query),
                                           dict(self.headers), body))
            if state.redirect_to:
                self.send_response(302)
                self.send_header("Location", state.redirect_to + parts.path)
                self.end_headers()
                return
            if state.error:
                self._send(*state.error)
                return
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                self._fail(401, "bad token")
                return
            self._route(method, parts.path, parse_qs(parts.query), body)

        def _route(self, method: str, path: str, query: dict, body: Any) -> None:
            if method == "GET" and path == "/api/secret-recipients":
                return self._ok(state.recipients)
            if method == "GET" and path == "/api/units":
                codes = sorted(state.units)
                if state.unit_page_size is None:
                    return self._ok([state.units[c] for c in codes])
                start = int((query.get("cursor") or ["0"])[0])
                page = codes[start:start + state.unit_page_size]
                nxt = start + state.unit_page_size
                return self._ok({"items": [state.units[c] for c in page],
                                 "next_cursor": str(nxt) if nxt < len(codes) else None})
            if m := _CIPHER.match(path):
                for s in state.secrets.get(unquote(m[1]), []):
                    if s["id"] == unquote(m[2]):
                        return self._ok({"ciphertext": s["ciphertext"]})
                return self._fail(404, "no such secret")
            if m := _SECRETS.match(path):
                if method == "GET":
                    return self._ok([{k: v for k, v in s.items() if k != "ciphertext"}
                                     for s in state.secrets.get(unquote(m[1]), [])])
                return self._put_secret(unquote(m[1]), body)
            if (m := _EVENTS.match(path)) and method == "POST":
                if not body.get("idempotency_key"):
                    return self._fail(422, "idempotency_key is required")
                state.events.append((unquote(m[1]), body))
                event = {"id": state.next_id(), "kind": body["kind"], "payload": body["payload"]}
                return self._ok({"event": event, "replayed": False}, 201)
            if (m := _ATTACH.match(path)) and method == "POST":
                row = {"id": state.next_id(), "code": unquote(m[1]), "body": body}
                state.attachments.append(row)
                return self._ok({"id": row["id"], "file_type": "test_report"}, 201)
            if (m := _UNIT.match(path)) and method == "GET":
                if unquote(m[1]) in state.units:
                    return self._ok(state.units[unquote(m[1])])
                return self._fail(404, "unit not found")
            return self._fail(404, "no route")

        def _put_secret(self, code: str, body: dict) -> None:
            if len(body.get("recipient_ids") or []) < 2:
                return self._fail(422, "at least two recipients")
            by_id = {r["id"]: r for r in state.recipients}
            for s in state.secrets.setdefault(code, []):
                if s["kind"] == body["kind"] and s["label"] == body["label"] and not s["superseded_at"]:
                    s["superseded_at"] = "2026-12-11T10:00:00Z"
            row = {
                "id": state.next_id(), "kind": body["kind"], "label": body["label"],
                "recipients": [{"id": i, "name": by_id[i]["name"]} for i in body["recipient_ids"]],
                "created_at": "2026-12-11T09:00:00Z", "superseded_at": None,
                "ciphertext": body["ciphertext"],
            }
            state.secrets[code].append(row)
            return self._ok({k: v for k, v in row.items() if k != "ciphertext"}, 201)

        def do_GET(self):  # noqa: N802
            self._handle("GET")

        def do_POST(self):  # noqa: N802
            self._handle("POST")

    return Handler


class FakeServer:
    def __init__(self) -> None:
        self.state = FakeState()
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def client(self) -> Client:
        return Client(self.url, TOKEN)


@pytest.fixture
def server():
    srv = FakeServer()
    yield srv
    srv.close()


class FakeAge(Age):
    """Reversible stand-in for age: base64 inside an armor frame.

    Records what it was asked so tests can check recipients and that the
    identity file was the one configured.
    """

    def __init__(self) -> None:
        super().__init__("age")
        self.encrypt_calls: list[list[str]] = []
        self.decrypt_identities: list[str] = []

    def encrypt(self, plaintext: bytes, recipients: list[str]) -> str:
        if len(set(recipients)) < 2:
            raise CliError("refusing fewer than two recipients")
        self.encrypt_calls.append(sorted(recipients))
        return ("-----BEGIN AGE ENCRYPTED FILE-----\n"
                + base64.b64encode(plaintext[::-1]).decode() + "\n"
                + "-----END AGE ENCRYPTED FILE-----\n")

    def decrypt(self, ciphertext: str, identity_file) -> bytes:
        self.decrypt_identities.append(str(identity_file))
        return base64.b64decode(ciphertext.splitlines()[1])[::-1]


@pytest.fixture
def fake_age() -> FakeAge:
    return FakeAge()


@pytest.fixture(autouse=True)
def trusted(tmp_path, monkeypatch):
    """A trusted-recipients file holding the two standard keys.

    Returns a function that adds more keys to it (or, given none, deletes
    it), the way a human runs ``recipients --trust`` after checking.
    """
    path = tmp_path / "trusted-recipients.txt"
    monkeypatch.setenv("SM_UNIT_RECIPIENTS", str(path))
    path.write_text("".join(f"{r['age_recipient']}  # {r['name']}\n" for r in two_recipients()))

    def trust(*keys: str) -> None:
        if not keys:
            path.unlink()
            return
        with path.open("a") as fh:
            fh.writelines(f"{k}\n" for k in keys)

    return trust


def two_recipients() -> list[dict]:
    return [
        {"id": "r1", "name": "yk-main", "age_recipient": "age1yubikey1qmainmainmain"},
        {"id": "r2", "name": "yk-backup", "age_recipient": "age1yubikey1qbackupbackup"},
    ]
