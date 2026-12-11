"""Unit secrets (ADR-0038, alembic 0101): the server stores age ciphertext it cannot read.

Pins: the shape/size/recipient rules, supersede-and-keep, owner/admin-only
ciphertext fetch with one audit row per fetch and no unit event, the
``secret_added`` event carrying kind + label only, and that the ciphertext
appears in no response other than the dedicated route.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import logging
import os
import shutil
import subprocess
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.domain.audit.models import AuditLog
from app.domain.units.models import UnitEvent
from app.domain.units.secret_models import MAX_CIPHERTEXT_BYTES, UnitSecret
from app.main import _scrub_event
from tests.test_mcp import _join_workspace, _mint, call, mcp_session

APP_DIR = Path(__file__).resolve().parent.parent / "app"

# --- helpers -------------------------------------------------------------------------

_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _polymod(values):
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (top >> i) & 1 else 0
    return chk


def age_recipient(hrp: str = "age", payload: bytes | None = None) -> str:
    """A checksum-valid bech32 age recipient over random bytes."""
    data8 = payload or os.urandom(32)
    acc, bits, data5 = 0, 0, []
    for b in data8:
        acc = (acc << 8) | b
        bits += 8
        while bits >= 5:
            bits -= 5
            data5.append((acc >> bits) & 31)
    if bits:
        data5.append((acc << (5 - bits)) & 31)
    expanded = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]
    pm = _polymod(expanded + data5 + [0] * 6) ^ 1
    checksum = [(pm >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(_CHARSET[d] for d in data5 + checksum)


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode().rstrip("=")


def armour(raw: bytes) -> str:
    text = base64.b64encode(raw).decode()
    lines = [text[i : i + 64] for i in range(0, len(text), 64)]
    return (
        "-----BEGIN AGE ENCRYPTED FILE-----\n"
        + "\n".join(lines)
        + "\n-----END AGE ENCRYPTED FILE-----\n"
    )


def age_file(stanzas: list[str], body_bytes: int = 300) -> str:
    """An armoured age v1 file with these stanza lines (each gets a body)."""
    header = "age-encryption.org/v1\n" + "".join(
        f"-> {line}\n{_b64(os.urandom(32))}\n" for line in stanzas
    )
    header += f"--- {_b64(os.urandom(32))}\n"
    return armour(header.encode() + os.urandom(body_bytes))


def armored(body_bytes: int = 300, recipients: int = 2) -> str:
    """Shaped like `age -a -r K1 -r K2`: one X25519 stanza per native key."""
    return age_file(
        [f"X25519 {_b64(os.urandom(32))}" for _ in range(recipients)], body_bytes
    )


def _marker(ciphertext: str) -> str:
    """The first base64 line — unique enough to scan any payload for."""
    return ciphertext.split("\n")[1]


def _recipient(client, name="YubiKey A", value=None) -> str:
    r = client.post(
        "/api/secret-recipients", json={"name": name, "age_recipient": value or age_recipient()}
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]["id"]


def _unit(client, name="Board S") -> dict:
    part = client.post("/api/parts", json={"name": name, "part_type": "local"}).json()["data"]
    r = client.post("/api/units", json={"part_id": part["id"], "kind": "board"})
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _add(client, unit_id, recipients, ciphertext=None, kind="mcu_key", label="app"):
    return client.post(
        f"/api/units/{unit_id}/secrets",
        json={
            "kind": kind,
            "label": label,
            "ciphertext": ciphertext or armored(),
            "recipient_ids": recipients,
        },
    )


@pytest.fixture
def setup(authed_client):
    recips = [_recipient(authed_client, "YK-1"), _recipient(authed_client, "YK-2")]
    return authed_client, _unit(authed_client), recips


# --- recipients ------------------------------------------------------------------------


def test_recipient_validation_and_uniqueness(authed_client):
    value = age_recipient()
    _recipient(authed_client, "YK-1", value)
    dup = authed_client.post(
        "/api/secret-recipients", json={"name": "again", "age_recipient": value.upper()}
    )
    assert dup.status_code == 409 and dup.json()["code"] == "secret_recipient.taken"

    good = age_recipient()
    bad_checksum = good[:-1] + ("q" if good[-1] != "q" else "p")
    for bad in (bad_checksum, "ssh-ed25519 AAAA", good[:10] + good[10:].upper(), "age1short"):
        r = authed_client.post(
            "/api/secret-recipients", json={"name": "bad", "age_recipient": bad}
        )
        assert r.status_code == 422, (bad, r.text)
        assert r.json()["code"] == "secret_recipient.invalid"

    yubikey = age_recipient("age1yubikey", os.urandom(33))
    _recipient(authed_client, "YK plugin", yubikey)
    listed = authed_client.get("/api/secret-recipients").json()["data"]
    assert {r["age_recipient"] for r in listed} == {value, yubikey}
    assert all(r["added_by"] for r in listed)


def test_archive_frees_the_recipient_string_and_lists_split(authed_client, db):
    value = age_recipient()
    rid = _recipient(authed_client, "YK-1", value)
    r = authed_client.delete(f"/api/secret-recipients/{rid}")
    assert r.status_code == 200 and r.json()["data"]["archived_at"]
    assert authed_client.get("/api/secret-recipients").json()["data"] == []
    archived = authed_client.get("/api/secret-recipients?archived=true").json()["data"]
    assert [a["id"] for a in archived] == [rid]
    _recipient(authed_client, "YK-1 re-added", value)
    actions = db.execute(
        select(AuditLog.action).where(AuditLog.target_type == "secret_recipient")
    ).scalars().all()
    assert sorted(actions) == [
        "secret_recipient.added",
        "secret_recipient.added",
        "secret_recipient.archived",
    ]


def test_member_reads_recipients_but_cannot_change_them(authed_client):
    rid = _recipient(authed_client)
    member = _join_workspace(authed_client, "member")
    assert member.get("/api/secret-recipients").status_code == 200
    r = member.post(
        "/api/secret-recipients", json={"name": "m", "age_recipient": age_recipient()}
    )
    assert r.status_code == 403
    assert member.delete(f"/api/secret-recipients/{rid}").status_code == 403
    admin = _join_workspace(authed_client, "admin")
    assert admin.delete(f"/api/secret-recipients/{rid}").status_code == 200


def test_an_api_token_cannot_change_the_recipient_list(authed_client):
    """Who every secret is encrypted to is a credential: browser session only.

    A leaked full-scope owner token (a flashing bench holds one) could
    otherwise add its own key and have every later `secret put` /
    `rewrap` encrypt to it.
    """
    rid = _recipient(authed_client)
    headers = {"Authorization": f"Bearer {_mint(authed_client, scope='full')['token']}"}
    assert authed_client.get("/api/secret-recipients", headers=headers).status_code == 200
    r = authed_client.post(
        "/api/secret-recipients",
        json={"name": "intruder", "age_recipient": age_recipient()},
        headers=headers,
    )
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "auth.token_no_token_management"
    r = authed_client.delete(f"/api/secret-recipients/{rid}", headers=headers)
    assert r.status_code == 403, r.text
    listed = authed_client.get("/api/secret-recipients").json()["data"]
    assert [x["id"] for x in listed] == [rid]


# --- adding secrets ------------------------------------------------------------------------


def test_add_secret_validation(setup, authed_client):
    client, unit, recips = setup
    uid = unit["id"]
    assert _add(client, uid, recips[:1]).json()["code"] == "unit_secret.recipients"
    assert _add(client, uid, [recips[0], recips[0]]).json()["code"] == "unit_secret.recipients"
    for bad in (
        "plaintext key 00112233",
        "-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n",  # no footer
        "-----BEGIN AGE ENCRYPTED FILE-----\nnot base64!\n-----END AGE ENCRYPTED FILE-----",
        "-----BEGIN AGE ENCRYPTED FILE-----\nYWJjé\n-----END AGE ENCRYPTED FILE-----",
        "  -----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----",
    ):
        r = _add(client, uid, recips, ciphertext=bad)
        assert r.status_code == 422, (bad, r.text)
        assert r.json()["code"] == "unit_secret.invalid"
        assert bad not in r.text
    big = armored(MAX_CIPHERTEXT_BYTES)
    r = _add(client, uid, recips, ciphertext=big)
    assert r.status_code == 413 and r.json()["code"] == "unit_secret.too_large"
    r = client.post(
        f"/api/units/{uid}/secrets",
        json={"kind": "root_password", "ciphertext": armored(), "recipient_ids": recips},
    )
    assert r.status_code == 422
    # Unknown recipient id: 404, archived recipient: 422.
    assert _add(client, uid, [recips[0], str(UUID(int=7))]).status_code == 404
    client.delete(f"/api/secret-recipients/{recips[1]}")
    assert _add(client, uid, recips).json()["code"] == "unit_secret.recipients"
    assert client.get(f"/api/units/{uid}/secrets").json()["data"] == []


def _yubikey() -> tuple[str, str]:
    """An ``age1yubikey1…`` recipient and its piv-p256 stanza tag."""
    point = bytes([2]) + os.urandom(32)  # compressed P-256 point shape
    tag = _b64(hashlib.sha256(point).digest()[:4])
    return age_recipient("age1yubikey", point), tag


def test_the_age_header_must_back_the_claimed_recipients(setup):
    """recipient_ids are a claim; the (plaintext) age header is checked against it."""
    client, unit, recips = setup
    uid = unit["id"]
    plain = armour(b"\x00\x11\x22\x33 an unencrypted mcu key")
    one_key = armored(recipients=1)
    grease_padded = age_file([f"X25519 {_b64(os.urandom(32))}", "Zz-grease a b"])
    scrypt = age_file([f"scrypt {_b64(os.urandom(16))} 18", f"X25519 {_b64(os.urandom(32))}"])
    no_intro = armour(b"-> X25519 abc\n\n--- mac\npayload")
    for bad, code in (
        (plain, "unit_secret.invalid"),
        (no_intro, "unit_secret.invalid"),
        (one_key, "unit_secret.recipients"),
        (grease_padded, "unit_secret.recipients"),
        (scrypt, "unit_secret.recipients"),
    ):
        r = _add(client, uid, recips, ciphertext=bad)
        assert r.status_code == 422, r.text
        assert r.json()["code"] == code
    assert client.get(f"/api/units/{uid}/secrets").json()["data"] == []
    assert _add(client, uid, recips, ciphertext=armored(recipients=3)).status_code == 201


def test_yubikey_stanzas_must_carry_each_claimed_keys_tag(authed_client):
    (yk_a, tag_a), (yk_b, tag_b), (_other, tag_other) = _yubikey(), _yubikey(), _yubikey()
    recips = [_recipient(authed_client, "YK-A", yk_a), _recipient(authed_client, "YK-B", yk_b)]
    uid = _unit(authed_client)["id"]
    epk = _b64(bytes([3]) + os.urandom(32))
    swapped = age_file([f"piv-p256 {tag_a} {epk}", f"piv-p256 {tag_other} {epk}"])
    r = _add(authed_client, uid, recips, ciphertext=swapped)
    assert r.status_code == 422 and r.json()["code"] == "unit_secret.recipients", r.text
    good = age_file([f"piv-p256 {tag_b} {epk}", f"piv-p256 {tag_a} {epk}"])
    assert _add(authed_client, uid, recips, ciphertext=good).status_code == 201


@pytest.mark.skipif(shutil.which("age") is None, reason="needs the age binary")
def test_real_age_output_passes_and_a_single_key_file_does_not(authed_client, tmp_path):
    keys = []
    for name in ("a", "b"):
        out = subprocess.run(
            ["age-keygen", "-o", str(tmp_path / name)], capture_output=True, text=True, check=True
        )
        keys.append(out.stderr.strip().rsplit(" ", 1)[-1])
    recips = [_recipient(authed_client, "K-A", keys[0]), _recipient(authed_client, "K-B", keys[1])]
    uid = _unit(authed_client)["id"]

    def encrypt(*to: str) -> str:
        argv = ["age", "-a", *(x for k in to for x in ("-r", k))]
        done = subprocess.run(argv, input=b"mcu key", capture_output=True, check=True)
        return done.stdout.decode()

    r = _add(authed_client, uid, recips, ciphertext=encrypt(keys[0]))
    assert r.status_code == 422 and r.json()["code"] == "unit_secret.recipients", r.text
    assert _add(authed_client, uid, recips, ciphertext=encrypt(*keys)).status_code == 201


def test_add_records_secret_added_event_with_kind_and_label_only(setup, db):
    client, unit, recips = setup
    ct = armored()
    r = _add(client, unit["id"], recips, ciphertext=ct, kind="readout_key", label="rdp")
    assert r.status_code == 201, r.text
    body = r.json()["data"]
    assert body["kind"] == "readout_key" and body["current"] and body["superseded_id"] is None
    assert [x["id"] for x in body["recipients"]] == recips
    events = client.get(f"/api/units/{unit['id']}/events").json()["data"]
    assert events[-1]["kind"] == "secret_added"
    assert events[-1]["payload"] == {"kind": "readout_key", "label": "rdp"}
    row = db.execute(
        select(AuditLog).where(AuditLog.action == "unit_secret.added")
    ).scalar_one()
    assert row.comment == "kind=readout_key"
    assert row.target_ids == [UUID(body["id"]), UUID(unit["id"])]


def test_same_unit_kind_label_supersedes_and_keeps_history(setup, db):
    client, unit, recips = setup
    first = _add(client, unit["id"], recips).json()["data"]
    other_label = _add(client, unit["id"], recips, label="boot").json()["data"]
    second = _add(client, unit["id"], recips).json()["data"]
    assert second["superseded_id"] == first["id"]

    listed = {s["id"]: s for s in client.get(f"/api/units/{unit['id']}/secrets").json()["data"]}
    assert set(listed) == {first["id"], second["id"], other_label["id"]}
    assert listed[first["id"]]["current"] is False
    assert listed[first["id"]]["superseded_by_id"] == second["id"]
    assert listed[second["id"]]["current"] and listed[other_label["id"]]["current"]


def test_by_code_routes(setup):
    client, unit, recips = setup
    code = unit["code"].lower()
    # The sm-unit CLI sends label null when none is given; null == "".
    r = client.post(
        f"/api/units/by-code/{code}/secrets",
        json={"kind": "sim_pin", "label": None, "ciphertext": armored(), "recipient_ids": recips},
    )
    assert r.status_code == 201, r.text
    assert r.json()["data"]["label"] == ""
    r = client.post(
        f"/api/units/by-code/{code}/secrets",
        json={"kind": "sim_pin", "label": "", "ciphertext": armored(), "recipient_ids": recips},
    )
    assert r.status_code == 201, r.text
    assert r.json()["data"]["superseded_id"]
    sid = r.json()["data"]["id"]
    listed = client.get(f"/api/units/by-code/{code}/secrets").json()["data"]
    assert [s["id"] for s in listed if s["current"]] == [sid]
    fetched = client.get(f"/api/units/by-code/{code}/secrets/{sid}/ciphertext")
    assert fetched.status_code == 200
    assert fetched.json()["data"]["ciphertext"].startswith("-----BEGIN AGE")


def _bearer(client, **body) -> dict[str, str]:
    return {"Authorization": f"Bearer {_mint(client, **body)['token']}"}


def test_ciphertext_and_secret_writes_refuse_an_ordinary_api_token(setup):
    """A `full` token (agents, scripts, MCP clients hold one) never moves
    ciphertext in or out; only a session or a `secrets` token does."""
    client, unit, recips = setup
    sid = _add(client, unit["id"], recips).json()["data"]["id"]
    code = unit["code"]
    body = {"kind": "mcu_key", "label": "b", "ciphertext": armored(), "recipient_ids": recips}

    for headers in (_bearer(client, scope="full"), _bearer(client, scope="full", read_only=True)):
        for url in (
            f"/api/units/{unit['id']}/secrets/{sid}/ciphertext",
            f"/api/units/by-code/{code}/secrets/{sid}/ciphertext",
        ):
            r = client.get(url, headers=headers)
            assert r.status_code == 403, r.text
            assert r.json()["code"] == "auth.token_scope"
            assert "BEGIN AGE" not in r.text
    full = _bearer(client, scope="full")
    for url in (f"/api/units/{unit['id']}/secrets", f"/api/units/by-code/{code}/secrets"):
        r = client.post(url, json=body, headers=full)
        assert r.status_code == 403, r.text
        assert r.json()["code"] == "auth.token_scope"
    # Metadata stays readable; it names kinds and recipients, never bytes.
    listed = client.get(f"/api/units/{unit['id']}/secrets", headers=full)
    assert listed.status_code == 200 and len(listed.json()["data"]) == 1


def test_a_secrets_token_reaches_the_sm_unit_routes_and_nothing_else(setup):
    client, unit, recips = setup
    ct = armored()
    code = unit["code"]
    headers = _bearer(client, scope="secrets")
    body = {"kind": "mcu_key", "label": "app", "ciphertext": ct, "recipient_ids": recips}

    added = client.post(f"/api/units/by-code/{code}/secrets", json=body, headers=headers)
    assert added.status_code == 201, added.text
    sid = added.json()["data"]["id"]
    fetched = client.get(
        f"/api/units/by-code/{code}/secrets/{sid}/ciphertext", headers=headers
    )
    assert fetched.status_code == 200 and fetched.json()["data"] == {"ciphertext": ct}
    for url in ("/api/secret-recipients", "/api/units", f"/api/units/by-code/{code}",
                f"/api/units/by-code/{code}/secrets"):
        assert client.get(url, headers=headers).status_code == 200, url

    refused = [
        ("GET", "/api/parts", None),
        ("GET", "/api/tokens", None),
        ("GET", f"/api/units/{unit['id']}", None),
        ("GET", f"/api/units/{unit['id']}/secrets/{sid}/ciphertext", None),
        ("POST", f"/api/units/by-code/{code}/events", {"kind": "note", "payload": {}}),
        ("POST", "/api/units", {"part_id": unit["part_id"], "kind": "board"}),
    ]
    for method, url, payload in refused:
        r = client.request(method, url, json=payload, headers=headers)
        assert r.status_code == 403, (method, url, r.text)
        assert r.json()["code"] == "auth.token_scope"


def test_a_read_only_secrets_token_fetches_but_cannot_store(setup):
    client, unit, recips = setup
    sid = _add(client, unit["id"], recips).json()["data"]["id"]
    code = unit["code"]
    headers = _bearer(client, scope="secrets", read_only=True)

    r = client.get(f"/api/units/by-code/{code}/secrets/{sid}/ciphertext", headers=headers)
    assert r.status_code == 200, r.text
    body = {"kind": "mcu_key", "label": "b", "ciphertext": armored(), "recipient_ids": recips}
    assert client.post(
        f"/api/units/by-code/{code}/secrets", json=body, headers=headers
    ).status_code == 403


def test_db_refuses_rewriting_a_stored_ciphertext(setup, db):
    client, unit, recips = setup
    sid = _add(client, unit["id"], recips).json()["data"]["id"]
    with pytest.raises(DBAPIError):
        with db.begin_nested():
            db.execute(
                text("UPDATE unit_secrets SET ciphertext = :c WHERE id = :id"),
                {"c": armored(), "id": sid},
            )
    with pytest.raises(DBAPIError):
        with db.begin_nested():
            db.execute(
                text("UPDATE unit_secrets SET ciphertext = 'plain' WHERE id = :id"), {"id": sid}
            )


# --- fetching ---------------------------------------------------------------------------------


def test_owner_fetch_returns_exact_ciphertext_audits_and_writes_no_event(setup, db):
    client, unit, recips = setup
    ct = armored()
    sid = _add(client, unit["id"], recips, ciphertext=ct).json()["data"]["id"]
    events_before = db.execute(select(func.count()).select_from(UnitEvent)).scalar_one()

    for _ in range(2):
        r = client.get(f"/api/units/{unit['id']}/secrets/{sid}/ciphertext")
        assert r.status_code == 200, r.text
        assert r.json()["data"] == {"ciphertext": ct}
        assert r.headers["cache-control"] == "no-store"

    assert db.execute(select(func.count()).select_from(UnitEvent)).scalar_one() == events_before
    rows = db.execute(
        select(AuditLog).where(AuditLog.action == "unit_secret.fetched")
    ).scalars().all()
    assert len(rows) == 2
    assert all(r.comment == "kind=mcu_key" for r in rows)


def test_member_may_add_and_list_but_not_fetch(setup, db):
    client, unit, recips = setup
    member = _join_workspace(client, "member")
    r = _add(member, unit["id"], recips)
    assert r.status_code == 201, r.text
    sid = r.json()["data"]["id"]
    assert member.get(f"/api/units/{unit['id']}/secrets").status_code == 200
    denied = member.get(f"/api/units/{unit['id']}/secrets/{sid}/ciphertext")
    assert denied.status_code == 403
    assert "BEGIN AGE" not in denied.text
    assert (
        db.execute(
            select(func.count()).select_from(AuditLog).where(
                AuditLog.action == "unit_secret.fetched"
            )
        ).scalar_one()
        == 0
    )
    viewer = _join_workspace(client, "viewer")
    assert _add(viewer, unit["id"], recips).status_code == 403
    admin = _join_workspace(client, "admin")
    assert admin.get(f"/api/units/{unit['id']}/secrets/{sid}/ciphertext").status_code == 200


def test_fetch_of_a_secret_of_another_unit_is_404(setup):
    client, unit, recips = setup
    sid = _add(client, unit["id"], recips).json()["data"]["id"]
    other = _unit(client, "Other board")
    assert client.get(f"/api/units/{other['id']}/secrets/{sid}/ciphertext").status_code == 404


# --- ciphertext appears nowhere else -------------------------------------------------------


async def test_ciphertext_appears_in_no_other_response(setup, db, caplog):
    client, unit, recips = setup
    caplog.set_level(logging.DEBUG)
    ct = armored()
    mark = _marker(ct)
    added = _add(client, unit["id"], recips, ciphertext=ct)
    assert added.status_code == 201
    parent = _unit(client, "Device S")
    client.post(f"/api/units/{parent['id']}/install", json={"child_unit_id": unit["id"]})
    sid = added.json()["data"]["id"]
    fetched = client.get(f"/api/units/{unit['id']}/secrets/{sid}/ciphertext")
    assert mark in fetched.text  # the scan below is meaningful

    responses = [
        added,
        client.get(f"/api/units/{unit['id']}"),
        client.get(f"/api/units/by-code/{unit['code']}"),
        client.get(f"/api/units/{parent['id']}"),
        client.get("/api/units"),
        client.get(f"/api/units?q={unit['code']}"),
        client.get(f"/api/units/{unit['id']}/events"),
        client.get(f"/api/units/{unit['id']}/secrets"),
        client.get(f"/api/units/by-code/{unit['code']}/secrets"),
        client.get("/api/secret-recipients"),
        client.get("/api/audit"),
        client.get(f"/api/parts/{unit['part_id']}"),
        client.get(f"/api/parts/{unit['part_id']}/activity"),
    ]
    for r in responses:
        assert r.status_code in (200, 201), (r.request.url, r.text)
        assert mark not in r.text, r.request.url
        assert "BEGIN AGE" not in r.text, r.request.url

    token = _mint(client, read_only=True)["token"]
    async with mcp_session(token) as session:
        for tool, args in (
            ("export_parts", {}),
            ("get_part", {"id_or_mpn": unit["part_id"]}),
            ("search_parts", {"query": "Board S"}),
        ):
            out = await call(session, tool, **args)
            assert mark not in str(out), tool

    comments = db.execute(select(AuditLog.comment)).scalars().all()
    assert not any(c and mark in c for c in comments)
    payloads = db.execute(select(UnitEvent.payload)).scalars().all()
    assert not any(mark in str(p) for p in payloads)
    assert not any(mark in rec.getMessage() or mark in str(rec.__dict__) for rec in caplog.records)


def test_only_the_secrets_modules_touch_the_ciphertext_attribute():
    allowed = {
        APP_DIR / "domain" / "units" / "secrets.py",
        APP_DIR / "domain" / "units" / "secret_models.py",
        APP_DIR / "domain" / "units" / "schemas.py",
        APP_DIR / "api" / "routes" / "unit_secrets.py",
    }
    offenders = []
    for path in APP_DIR.rglob("*.py"):
        if path in allowed:
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "ciphertext":
                offenders.append(f"{path}:{node.lineno}")
    assert offenders == []


def test_sentry_scrubber_cuts_age_blocks_from_messages_and_breadcrumbs():
    ct = armored()
    event = {
        "message": f"boom {ct} tail",
        "breadcrumbs": {"values": [{"message": f"sql {ct[:120]}"}]},
        "exception": {"values": [{"value": f"err {ct}"}]},
    }
    out = _scrub_event(event, None)
    flat = str(out)
    assert _marker(ct) not in flat and "BEGIN AGE" not in flat
    assert out["message"].endswith(" tail")


def test_metadata_queries_do_not_load_ciphertext(setup, db):
    client, unit, recips = setup
    _add(client, unit["id"], recips)
    db.expire_all()
    row = db.execute(select(UnitSecret)).scalar_one()
    assert "ciphertext" not in row.__dict__
