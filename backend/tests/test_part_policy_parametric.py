"""Built-in completeness for parts in a parametric category (plan Phase 4,
item 13): the spec keys the category's Value template reads, plus
`package`, are required for "complete" — on policy-status, validate and
the MCP create's `incomplete` list. `domain/part_policy/parametric.py`.
"""
from __future__ import annotations

import pytest

from tests._factories import create_part
from tests.test_cad_category_resolution import _map, _patch
from tests.test_kicad_api import Tenant, _set_spec
from tests.test_mcp import _mint, call, mcp_session

TEMPLATE = "{capacitance} {voltage_rating} {package}"


@pytest.fixture
def ws(db) -> Tenant:
    return Tenant()


def _parametric(ws: Tenant, *, template: str | None = TEMPLATE) -> dict:
    symbol = ws.symbol("C")
    extra = {"value_template": template} if template else {}
    category = ws.category("Capacitors", **extra)
    _patch(ws, category["id"], default_symbol_id=symbol["id"])
    return category


def _status(ws: Tenant, part_id: str) -> dict:
    r = ws.session.get(f"/api/parts/{part_id}/policy-status")
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _spec_fields(missing: list[dict]) -> list[str]:
    return [m["field"] for m in missing if m["rule_id"] == "builtin:parametric_spec"]


def test_a_part_in_a_parametric_category_needs_its_template_keys_and_package(ws):
    category = _parametric(ws)
    part_id = create_part(ws.session, "100n", category_id=category["id"])

    status = _status(ws, part_id)

    assert status["complete"] is False
    assert _spec_fields(status["missing"]) == [
        "spec.capacitance",
        "spec.voltage_rating",
        "spec.package",
    ]
    item = status["missing"][0]
    assert item["key"] == "capacitance"
    assert item["when"] == "complete"
    assert "`capacitance`" in item["hint"]
    assert "set_part_specs" in item["hint"]


def test_filling_the_specs_completes_the_part(ws):
    category = _parametric(ws)
    part_id = create_part(ws.session, "100n", category_id=category["id"])
    _set_spec(ws, part_id, "capacitance", "100 nF")
    _set_spec(ws, part_id, "voltage_rating", "16 V")

    status = _status(ws, part_id)
    assert _spec_fields(status["missing"]) == ["spec.package"]

    _set_spec(ws, part_id, "package", "0402")
    assert _status(ws, part_id) == {"part_id": part_id, "complete": True, "missing": []}


def test_a_package_map_alone_makes_a_category_parametric(ws):
    footprint = ws.footprint("D_SOD-123")
    category = ws.category("Diodes", value_template="{mpn}")
    _map(ws, category["id"], "SOD-123", footprint["id"])
    part_id = create_part(ws.session, "1N4148W", category_id=category["id"])

    # `{mpn}` is a part column, not a spec: only `package` is asked for.
    assert _spec_fields(_status(ws, part_id)["missing"]) == ["spec.package"]


def test_the_template_is_inherited_from_an_ancestor(ws):
    root = _parametric(ws)
    leaf = ws.category("Ceramic", parent_id=root["id"])
    part_id = create_part(ws.session, "100n", category_id=leaf["id"])

    assert _spec_fields(_status(ws, part_id)["missing"]) == [
        "spec.capacitance",
        "spec.voltage_rating",
        "spec.package",
    ]


def test_a_non_parametric_category_requires_no_specs(ws):
    category = ws.category("ICs", value_template="{mpn} {package}")
    part_id = create_part(ws.session, "LM358", category_id=category["id"])

    assert _status(ws, part_id) == {"part_id": part_id, "complete": True, "missing": []}


def test_validate_reports_the_specs_without_blocking(ws):
    category = _parametric(ws)
    r = ws.session.post("/api/parts/validate", json={"name": "100n", "category_id": category["id"]})
    assert r.status_code == 200, r.text
    out = r.json()["data"]

    assert out["ok"] is True
    assert _spec_fields(out["missing"]) == [
        "spec.capacitance",
        "spec.voltage_rating",
        "spec.package",
    ]


async def test_mcp_create_part_lists_the_specs_as_incomplete(ws):
    category = _parametric(ws)
    token = _mint(ws.session)["token"]
    async with mcp_session(token) as s:
        out = await call(s, "create_part", name="100n", category_id=category["id"])
        assert out["created"] is True
        assert _spec_fields(out["incomplete"]) == [
            "spec.capacitance",
            "spec.voltage_rating",
            "spec.package",
        ]
        status = await call(s, "part_policy_status", part_id_or_mpn=out["part"]["id"])
    assert status["complete"] is False
    assert _spec_fields(status["missing"]) == _spec_fields(out["incomplete"])
