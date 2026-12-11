"""Upload-time duplicate check (parametric CAD plan item 12).

A symbol or footprint whose geometry signature (+ 3D model reference,
+ class when a category is known) equals an active entry's is answered
with that entry and `found_existing: true` — no twin is created. REST
routes and the MCP `upload_eda_asset` tool.
"""
from __future__ import annotations

import uuid

from sqlalchemy import func, select

from app.domain.eda.models import EdaFootprint, EdaSymbol
from tests._factories import create_part
from tests.test_footprint_dedupe import C_MODEL, R_MODEL, footprint_text, symbol_text
from tests.test_mcp import _b64, _mint, call, mcp_session


def _post(client, kind: str, text: str, filename: str, **data):
    ext = "kicad_mod" if kind == "footprints" else "kicad_sym"
    return client.post(
        f"/api/eda/{kind}",
        files={"file": (f"{filename}.{ext}", text.encode(), "application/octet-stream")},
        data={k: str(v) for k, v in data.items()},
    )


def _category(client, name: str) -> str:
    r = client.post("/api/categories", json={"name": name})
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]["id"]


def _count(db, Model) -> int:
    return db.execute(select(func.count()).select_from(Model)).scalar_one()


def test_a_footprint_twin_returns_the_existing_entry(authed_client, db):
    first = _post(authed_client, "footprints", footprint_text("0402"), "0402")
    assert first.status_code == 201, first.text
    assert first.json()["data"]["found_existing"] is False
    twin = _post(
        authed_client, "footprints", footprint_text("0402 (2)", dx=0.2), "0402 (2)"
    )
    assert twin.status_code == 200, twin.text
    body = twin.json()["data"]
    assert body["found_existing"] is True
    assert body["id"] == first.json()["data"]["id"]
    assert _count(db, EdaFootprint) == 1


def test_different_pads_or_models_are_created(authed_client, db):
    assert _post(authed_client, "footprints", footprint_text("a"), "a").status_code == 201
    other_model = footprint_text("b", model=C_MODEL)
    assert _post(authed_client, "footprints", other_model, "b").status_code == 201
    no_model = footprint_text("c", model=None)
    assert _post(authed_client, "footprints", no_model, "c").status_code == 201
    wider = footprint_text("d").replace("(size 0.56 0.62)", "(size 0.66 0.62)")
    assert _post(authed_client, "footprints", wider, "d").status_code == 201
    assert _count(db, EdaFootprint) == 4


def test_class_keeps_a_capacitor_and_a_resistor_footprint_apart(authed_client, db):
    caps, res = _category(authed_client, "Capacitors"), _category(authed_client, "Resistors")
    text = footprint_text("C_0402", model=None)
    assert _post(authed_client, "footprints", text, "C_0402", category_id=caps).status_code == 201
    r = _post(
        authed_client, "footprints", footprint_text("R_0402", model=None), "R_0402",
        category_id=res,
    )
    assert r.status_code == 201, r.text
    again = _post(
        authed_client, "footprints", footprint_text("C_0402 v2", model=None), "C_0402 v2",
        category_id=caps,
    )
    assert again.json()["data"]["found_existing"] is True
    assert again.json()["data"]["name"] == "C_0402"


def test_without_a_category_the_kicad_name_keeps_classes_apart(authed_client, db):
    """No category on either upload: pads alone cannot tell `R_0402` from
    `C_0402`, so the class the KiCad name states must not contradict the
    twin's. A capacitor re-upload under another C_ name still folds."""
    c = _post(authed_client, "footprints", footprint_text("C_0402", model=None), "C_0402")
    assert c.status_code == 201, c.text
    r = _post(authed_client, "footprints", footprint_text("R_0402", model=None), "R_0402")
    assert r.status_code == 201, r.text
    assert r.json()["data"]["found_existing"] is False
    again = _post(
        authed_client, "footprints", footprint_text("C_0402_v2", model=None), "C_0402_v2"
    )
    assert again.status_code == 200, again.text
    assert again.json()["data"]["name"] == "C_0402"
    assert _count(db, EdaFootprint) == 2


def test_a_canonical_upload_is_created_beside_a_manual_twin(authed_client, db):
    assert _post(authed_client, "footprints", footprint_text("0402"), "0402").status_code == 201
    canonical = _post(
        authed_client, "footprints", footprint_text("R_0402_1005Metric"),
        "R_0402_1005Metric", source="canonical",
    )
    assert canonical.status_code == 201, canonical.text
    assert canonical.json()["data"]["source"] == "canonical"


def test_a_foreign_category_is_still_a_404_on_the_twin_path(authed_client, db):
    assert _post(authed_client, "footprints", footprint_text("0402"), "0402").status_code == 201
    r = _post(
        authed_client, "footprints", footprint_text("0402 b"), "0402 b",
        category_id=uuid.uuid4(),
    )
    assert r.status_code == 404, r.text


def test_symbol_twins_match_on_pins_and_reference_prefix(authed_client, db):
    first = _post(authed_client, "symbols", symbol_text("R_10k"), "R_10k")
    assert first.status_code == 201, first.text
    twin = _post(authed_client, "symbols", symbol_text("R_1M"), "R_1M")
    assert twin.status_code == 200
    assert twin.json()["data"]["found_existing"] is True
    cap = _post(authed_client, "symbols", symbol_text("C_100n", ref="C"), "C_100n")
    assert cap.status_code == 201
    assert _count(db, EdaSymbol) == 2


async def test_mcp_upload_returns_and_wires_the_existing_entry(authed_client, db):
    r = authed_client.post(
        "/api/categories", json={"name": "Resistors", "library_slug": "resistors"}
    )
    assert r.status_code in (200, 201), r.text
    res = r.json()["data"]["id"]
    part = create_part(authed_client, "R 10k", category_id=res)
    token = _mint(authed_client)["token"]
    async with mcp_session(token) as s:
        first = await call(
            s, "upload_eda_asset", kind="footprint", filename="R_0402.kicad_mod",
            content_base64=_b64(footprint_text("R_0402", model=R_MODEL).encode()),
            category_slug="resistors",
        )
        twin = await call(
            s, "upload_eda_asset", kind="footprint", filename="R_0402_v.kicad_mod",
            content_base64=_b64(footprint_text("R_0402_v", dx=1).encode()),
            part_id=part,
        )
        config = await call(s, "get_part_eda", part_id=part)
    assert first["created"] is True
    assert twin["found_existing"] is True and twin["created"] is False
    assert twin["id"] == first["id"]
    assert twin["part_eda_updated"] is True
    assert config["footprint_id"] == first["id"]
    assert _count(db, EdaFootprint) == 1


def test_identical_bytes_under_another_name_are_a_twin(authed_client, db):
    text = footprint_text("0402")
    assert _post(authed_client, "footprints", text, "0402").status_code == 201
    renamed = _post(authed_client, "footprints", text, "x", name="0402 copy")
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["data"]["found_existing"] is True
    same = _post(authed_client, "footprints", text, "0402")
    assert same.status_code == 200
    assert same.json()["data"]["found_existing"] is False
    assert _count(db, EdaFootprint) == 1
