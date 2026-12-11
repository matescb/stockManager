"""Part names never carry a project role — the write-path enforcement.

`services/part_name_policy.py`, applied by REST create / PATCH, MCP
`create_part` and both `validate_part` doors:

* a parametric category (a value template naming a spec) ignores a
  supplied name and generates it, saying `name_generated: true`;
* elsewhere a role name is a 422 `part.name_has_role` with a
  `suggested_name` and a hint at the BOM line;
* only a CHANGED name is checked, so a part named by role before the
  rule stays patchable for every other field.

The detector's own table is `test_name_roles.py`. No workspace provider
is configured here, so `link_on_create` is a no-op and names fall back
to the MPN.
"""
from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.core.errors import ErrorCodes
from app.domain.parts.models import Part
from tests.test_mcp import _mint, call, mcp_session

RESISTOR_TEMPLATE = "{resistance} {tolerance} {package}"


def _category(client: TestClient, name: str, **extra: Any) -> str:
    r = client.post("/api/categories", json={"name": name, **extra})
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]["id"]


def _resistors(client: TestClient) -> str:
    return _category(
        client, "Resistors", value_template=RESISTOR_TEMPLATE, refdes_prefix="R"
    )


# ---------------------------------------------------------------------
# REST create
# ---------------------------------------------------------------------


def test_create_refuses_a_role_name_outside_parametric_categories(authed_client, db):
    r = authed_client.post(
        "/api/parts",
        json={"name": "STM32F103C8T6 - Servo integrator", "mpn": "STM32F103C8T6"},
    )
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["code"] == ErrorCodes.PART_NAME_HAS_ROLE
    assert body["role"] == "Servo integrator"
    assert body["suggested_name"] == "STM32F103C8T6"
    assert "BOM line" in body["hint"]
    assert db.query(Part).filter(Part.mpn == "STM32F103C8T6").count() == 0


def test_create_accepts_mpn_plus_generic_function(authed_client):
    r = authed_client.post(
        "/api/parts",
        json={"name": "TPS61022RWUR boost converter", "mpn": "TPS61022RWUR"},
    )
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["name"] == "TPS61022RWUR boost converter"
    assert data["name_generated"] is False


def test_create_accepts_a_review_name(authed_client):
    # The detector cannot decide, so the create must not refuse.
    r = authed_client.post("/api/parts", json={"name": "Bracket for enclosure"})
    assert r.status_code == 201, r.text


def test_create_in_parametric_category_ignores_the_supplied_name(authed_client):
    category_id = _resistors(authed_client)
    r = authed_client.post(
        "/api/parts",
        json={
            "name": "1M 1% - Return-node bias and servo sense",
            "mpn": "CRCW04021M00FKED",
            "category_id": category_id,
        },
    )
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    # No specs yet, so the template cannot render: the MPN names it.
    assert data["name"] == "CRCW04021M00FKED"
    assert data["name_generated"] is True


def test_create_in_parametric_category_without_mpn_still_checks_the_name(
    authed_client,
):
    category_id = _resistors(authed_client)
    r = authed_client.post(
        "/api/parts",
        json={"name": "100 nF 50V X7R - decoupling", "category_id": category_id},
    )
    assert r.status_code == 422, r.text
    assert r.json()["code"] == ErrorCodes.PART_NAME_HAS_ROLE


def test_mpn_template_category_is_not_parametric(authed_client):
    category_id = _category(authed_client, "MCUs", value_template="{mpn}")
    r = authed_client.post(
        "/api/parts",
        json={"name": "STM32G071 bypass", "mpn": "STM32G071", "category_id": category_id},
    )
    assert r.status_code == 422, r.text


# ---------------------------------------------------------------------
# REST PATCH
# ---------------------------------------------------------------------


def _legacy_role_part(db, workspace_id) -> Part:
    part = Part(
        workspace_id=workspace_id,
        part_type="local",
        name="1k 1% 0402 - TL431 ref low-Z filter R",
        mpn="RC0402FR-071KL",
    )
    db.add(part)
    db.commit()
    return part


def _workspace_id(client: TestClient):
    return client.get("/api/auth/me").json()["data"]["workspaces"][0]["id"]


def test_patch_of_an_unrelated_field_keeps_a_legacy_role_name(authed_client, db):
    part = _legacy_role_part(db, _workspace_id(authed_client))
    r = authed_client.patch(
        f"/api/parts/{part.id}",
        json={"description": "thick film", "name": part.name},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["name"] == "1k 1% 0402 - TL431 ref low-Z filter R"
    assert r.json()["data"]["name_generated"] is False


def test_patch_refuses_a_changed_role_name(authed_client):
    pid = authed_client.post("/api/parts", json={"mpn": "BAT54"}).json()["data"]["id"]
    r = authed_client.patch(f"/api/parts/{pid}", json={"name": "BAT54 D3"})
    assert r.status_code == 422, r.text
    assert r.json()["code"] == ErrorCodes.PART_NAME_HAS_ROLE
    ok = authed_client.patch(f"/api/parts/{pid}", json={"name": "BAT54 schottky diode"})
    assert ok.status_code == 200, ok.text


def test_patch_name_in_parametric_category_is_generated(authed_client):
    category_id = _resistors(authed_client)
    pid = authed_client.post(
        "/api/parts", json={"mpn": "RC0402FR-0710KL", "category_id": category_id}
    ).json()["data"]["id"]
    r = authed_client.patch(f"/api/parts/{pid}", json={"name": "10k pull-up for I2C"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["name"] == "RC0402FR-0710KL"
    assert r.json()["data"]["name_generated"] is True


# ---------------------------------------------------------------------
# validate (REST + MCP) and MCP create_part
# ---------------------------------------------------------------------


def test_rest_validate_reports_a_role_name(authed_client):
    r = authed_client.post(
        "/api/parts/validate",
        json={"name": "AMS1117-3.3 LDO for servo board", "mpn": "AMS1117-3.3"},
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["ok"] is False
    item = next(m for m in data["missing"] if m["rule_id"] == "builtin:name_has_role")
    assert item["role"] == "for servo board"
    assert item["suggested_name"] == "AMS1117-3.3 LDO"
    assert data["name_generated"] is False


def test_rest_validate_says_a_parametric_name_is_generated(authed_client):
    category_id = _resistors(authed_client)
    r = authed_client.post(
        "/api/parts/validate",
        json={"name": "10k R12", "mpn": "RC0402FR-0710KL", "category_id": category_id},
    )
    data = r.json()["data"]
    assert data["ok"] is True
    assert data["name_generated"] is True


async def test_mcp_create_part_returns_the_role_refusal(authed_client, db):
    token = _mint(authed_client)["token"]
    async with mcp_session(token) as s:
        out = await call(s, "create_part", name="BAT54 - D3 reverse protection", mpn="BAT54")
        assert out["created"] is False
        assert out["error"] == ErrorCodes.PART_NAME_HAS_ROLE
        assert out["suggested_name"] == "BAT54"
        assert out["role"] == "D3 reverse protection"

        checked = await call(s, "validate_part", name="BAT54 D3", mpn="BAT54")
        assert checked["ok"] is False

        made = await call(s, "create_part", name="BAT54 schottky diode", mpn="BAT54")
        assert made["created"] is True
        assert made["name_generated"] is False
    assert db.query(Part).filter(Part.mpn == "BAT54").count() == 1
