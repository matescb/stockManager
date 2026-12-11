"""Parametric-category CAD enforcement (plan Phase 4, item 11).

A part whose category supplies a hosted symbol (and maps its `package`
to a footprint) keeps the category's: vendor imports store the files but
do not attach them, and an explicit per-part symbol / footprint needs an
`override_reason`, which is audited. A non-parametric part behaves as
before. Everything goes through the HTTP API and the MCP tools
(`domain/eda/cad_enforcement.py`).
"""
from __future__ import annotations

import pytest

from app.domain.audit.models import AuditLog
from tests._factories import create_part
from tests.test_cad_category_resolution import _eda, _map, _patch
from tests.test_eda_import import _import_zip, _ok, _snapeda_zip
from tests.test_kicad_api import Tenant, _set_spec, _symbol_text
from tests.test_mcp import _b64, _mint, call, call_error, mcp_session

OVERRIDE = "part_eda.cad_override"


@pytest.fixture
def ws(db) -> Tenant:
    return Tenant()


@pytest.fixture
def caps(ws: Tenant) -> dict:
    """A parametric category: hosted `C` symbol, `0402` → `C_0402`."""
    symbol = ws.symbol("C")
    footprint = ws.footprint("C_0402")
    category = ws.category("Capacitors")
    _patch(ws, category["id"], default_symbol_id=symbol["id"])
    _map(ws, category["id"], "0402", footprint["id"])
    return {"category": category, "symbol": symbol, "footprint": footprint}


def _cap(ws: Tenant, caps: dict, *, package: str | None = "0402", mpn: str = "MYPART") -> str:
    part_id = create_part(ws.session, mpn, mpn=mpn, category_id=caps["category"]["id"])
    if package:
        _set_spec(ws, part_id, "package", package)
    return part_id


def _rows(db, action: str) -> list[AuditLog]:
    return list(db.query(AuditLog).filter(AuditLog.action == action).all())


# ---------------------------------------------------------------------
# REST: vendor zip import
# ---------------------------------------------------------------------


def test_zip_import_stores_but_does_not_attach_on_a_parametric_part(ws, caps, db):
    part_id = _cap(ws, caps)

    out = _ok(_import_zip(ws.session, part_id, _snapeda_zip()))

    # Stored in the library — provenance — …
    assert out["symbol"]["created"] is True
    assert out["footprint"]["created"] is True
    # … but the category's symbol and the mapped footprint win.
    assert out["inherited"] == ["footprint", "symbol"]
    assert out["overridden"] == []
    assert out["symbol_source"] == "category"
    assert out["footprint_source"] == "package_map"
    eda = _eda(ws, part_id) or {}
    assert eda.get("symbol_id") is None
    assert eda.get("footprint_id") is None
    assert _rows(db, OVERRIDE) == []


def test_zip_import_attaches_the_footprint_when_the_package_does_not_map(ws, caps):
    part_id = _cap(ws, caps, package="1210")

    out = _ok(_import_zip(ws.session, part_id, _snapeda_zip()))

    assert out["inherited"] == ["symbol"]
    assert out["footprint_source"] == "part"
    assert out["symbol_source"] == "category"
    eda = _eda(ws, part_id)
    assert eda["footprint_id"] == out["footprint"]["id"]
    assert eda["symbol_id"] is None


def test_zip_import_with_override_reason_attaches_and_audits(ws, caps, db):
    part_id = _cap(ws, caps)

    out = _ok(
        _import_zip(
            ws.session, part_id, _snapeda_zip(), override_reason="vendor pad has thermal via"
        )
    )

    assert out["inherited"] == []
    assert out["overridden"] == ["footprint", "symbol"]
    assert out["symbol_source"] == "part"
    eda = _eda(ws, part_id)
    assert eda["symbol_id"] == out["symbol"]["id"]
    assert eda["footprint_id"] == out["footprint"]["id"]
    (row,) = _rows(db, OVERRIDE)
    assert str(row.target_ids[0]) == part_id
    assert row.comment == "slots=footprint,symbol;reason=vendor pad has thermal via"


def test_zip_import_on_a_non_parametric_part_is_unchanged(ws):
    plain = ws.category("ICs")
    part_id = create_part(ws.session, "MYPART", mpn="MYPART", category_id=plain["id"])

    out = _ok(_import_zip(ws.session, part_id, _snapeda_zip()))

    assert out["inherited"] == []
    eda = _eda(ws, part_id)
    assert eda["symbol_id"] == out["symbol"]["id"]
    assert eda["footprint_id"] == out["footprint"]["id"]


# ---------------------------------------------------------------------
# REST: PUT /api/parts/{id}/eda
# ---------------------------------------------------------------------


def test_put_a_symbol_on_a_parametric_part_needs_a_reason(ws, caps, db):
    part_id = _cap(ws, caps)
    vendor = ws.symbol("GRM155")

    r = ws.session.put(f"/api/parts/{part_id}/eda", json={"symbol_id": vendor["id"]})
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["code"] == "eda.override_reason_required"
    assert body["slots"] == ["symbol"]
    assert body["inherited"]["symbol"]["source"] == "category"

    r = ws.session.put(
        f"/api/parts/{part_id}/eda",
        json={"symbol_id": vendor["id"], "override_reason": "needs the 3-pin variant"},
    )
    assert r.status_code == 200, r.text
    (row,) = _rows(db, OVERRIDE)
    assert row.comment == "slots=symbol;reason=needs the 3-pin variant"

    # Round-tripping the held value is not a new override.
    r = ws.session.put(
        f"/api/parts/{part_id}/eda", json={"symbol_id": vendor["id"], "value": "100n"}
    )
    assert r.status_code == 200, r.text
    assert len(_rows(db, OVERRIDE)) == 1


def test_put_an_external_footprint_needs_a_reason_only_when_the_package_maps(ws, caps):
    mapped = _cap(ws, caps, mpn="MAPPED")
    unmapped = _cap(ws, caps, package="1210", mpn="UNMAPPED")
    body = {"footprint_ref_external": "Capacitor_SMD:C_0402_1005Metric"}

    r = ws.session.put(f"/api/parts/{mapped}/eda", json=body)
    assert r.status_code == 422, r.text
    assert r.json()["slots"] == ["footprint"]

    r = ws.session.put(f"/api/parts/{unmapped}/eda", json=body)
    assert r.status_code == 200, r.text


def test_put_with_empty_slots_inherits_without_a_reason(ws, caps):
    part_id = _cap(ws, caps)
    r = ws.session.put(f"/api/parts/{part_id}/eda", json={"value": "100n"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["symbol_source"] == "category"


def test_put_on_a_non_parametric_part_needs_no_reason(ws):
    part_id = create_part(ws.session, "U1")
    vendor = ws.symbol("LM358")
    r = ws.session.put(f"/api/parts/{part_id}/eda", json={"symbol_id": vendor["id"]})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------
# MCP
# ---------------------------------------------------------------------


async def test_mcp_import_vendor_zip_reports_inherited(ws, caps):
    part_id = _cap(ws, caps)
    token = _mint(ws.session)["token"]
    async with mcp_session(token) as s:
        out = await call(
            s, "import_vendor_zip", part_id=part_id, content_base64=_b64(_snapeda_zip())
        )
    assert out["symbol"] == "inherited"
    assert out["footprint"] == "inherited"
    assert out["symbol_source"] == "category"
    assert out["footprint_source"] == "package_map"
    assert out["symbols"][0]["created"] is True
    assert (_eda(ws, part_id) or {}).get("symbol_id") is None


async def test_mcp_upload_eda_asset_does_not_wire_a_symbol_to_a_parametric_part(ws, caps):
    part_id = _cap(ws, caps)
    token = _mint(ws.session)["token"]
    async with mcp_session(token) as s:
        out = await call(
            s,
            "upload_eda_asset",
            kind="symbol",
            filename="GRM155.kicad_sym",
            content_base64=_b64(_symbol_text("GRM155").encode()),
            part_id=part_id,
        )
    assert out["created"] is True
    assert out["part_eda_updated"] is False
    assert out["symbol"] == "inherited"
    assert out["symbol_source"] == "category"


async def test_mcp_set_part_eda_needs_override_reason(ws, caps, db):
    part_id = _cap(ws, caps)
    vendor = ws.symbol("GRM155")
    token = _mint(ws.session)["token"]
    async with mcp_session(token) as s:
        message = await call_error(s, "set_part_eda", part_id=part_id, symbol_id=vendor["id"])
        assert "eda.override_reason_required" in message

        out = await call(
            s,
            "set_part_eda",
            part_id=part_id,
            symbol_id=vendor["id"],
            override_reason="asymmetric pinout",
        )
    assert out["symbol_source"] == "part"
    (row,) = _rows(db, OVERRIDE)
    assert row.comment == "slots=symbol;reason=asymmetric pinout"
