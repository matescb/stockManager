"""Parametric CAD phase 1: a part's symbol and footprint from its category.

ADR-0037. When a part has no symbol / footprint of its own, the KiCad
HTTP library resolves them from the category tree:

* symbol — the nearest category that names one; on it, the hosted
  `default_symbol_id` before the `default_symbol_ref` text;
* footprint — the part's `package` spec through the nearest category's
  package map, then the nearest `default_footprint_ref`.

Everything goes through the HTTP API (house rule); KiCad documents come
from `/kicad-api`, the reported sources from `GET /api/parts/{id}/eda`
and MCP `get_part_eda`.
"""
from __future__ import annotations

import pytest

from tests._factories import create_part
from tests.test_eda import _footprint_text
from tests.test_kicad_api import (
    Tenant,
    _part,
    _parts_in,
    _QueryCounter,
    _set_spec,
)
from tests.test_mcp import _mint, call, mcp_session


@pytest.fixture
def ws(db) -> Tenant:
    return Tenant()


def _footprint(ws: Tenant, entry: str, *, category_id: str | None = None) -> dict:
    """`Tenant.footprint`, but with pads that differ per entry name, as
    real `C_0402` / `C_0603` / vendor land patterns do. Identical pads
    would be answered by the upload's geometry-twin check with the first
    row, and these tests are about resolution, not deduplication."""
    pad = 0.5 + 0.1 * (sum(entry.encode()) % 50)
    data = {"category_id": category_id} if category_id else {}
    r = ws.session.post(
        "/api/eda/footprints",
        files={
            "file": (
                f"{entry}.kicad_mod",
                _footprint_text(entry).replace("(size 1 1)", f"(size {pad:.1f} {pad:.1f})", 1)
                .encode(),
                "application/octet-stream",
            )
        },
        data=data,
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _patch(ws: Tenant, category_id: str, **body) -> dict:
    r = ws.session.patch(f"/api/categories/{category_id}", json=body)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _map(ws: Tenant, category_id: str, package: str, footprint_id: str) -> dict:
    r = ws.session.put(
        f"/api/categories/{category_id}/package-footprints/{package}",
        json={"footprint_id": footprint_id},
    )
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]


def _doc(ws: Tenant, part_id: str) -> dict:
    r = ws.kicad.get(_part(part_id))
    assert r.status_code == 200, r.text
    return r.json()


def _eda(ws: Tenant, part_id: str) -> dict:
    r = ws.session.get(f"/api/parts/{part_id}/eda")
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _footprint_of(ws: Tenant, part_id: str) -> str | None:
    return _doc(ws, part_id)["fields"].get("footprint", {}).get("value")


# ---------------------------------------------------------------------
# Symbol
# ---------------------------------------------------------------------


def test_a_part_with_no_symbol_inherits_the_categorys_hosted_symbol(ws: Tenant):
    library = ws.category("Canonical", library_slug="canonical")
    symbol = ws.symbol("C", category_id=library["id"])
    caps = ws.category("Capacitors")
    _patch(ws, caps["id"], default_symbol_id=symbol["id"])
    part_id = create_part(ws.session, "100n", category_id=caps["id"])

    # Rendered with the SYMBOL's own category slug, like a part's own.
    assert _doc(ws, part_id)["symbolIdStr"] == "PCM_SM_canonical:C"


def test_the_part_outranks_the_category(ws: Tenant):
    symbol = ws.symbol("C")
    own = ws.symbol("C_Vendor")
    caps = ws.category("Capacitors")
    _patch(ws, caps["id"], default_symbol_id=symbol["id"])

    external = create_part(ws.session, "ext", category_id=caps["id"])
    # A per-part symbol in a category that supplies one is an override
    # (`cad_enforcement.py`), so it carries a reason.
    ws.configure(external, symbol_ref_external="Device:C_Small", override_reason="test")
    hosted = create_part(ws.session, "own", category_id=caps["id"])
    ws.configure(hosted, symbol_id=own["id"], override_reason="test")

    assert _doc(ws, external)["symbolIdStr"] == "Device:C_Small"
    assert _doc(ws, hosted)["symbolIdStr"] == "PCM_SM_uncategorized:C_Vendor"
    assert _eda(ws, external)["symbol_source"] == "part_external"
    assert _eda(ws, hosted)["symbol_source"] == "part"


def test_hosted_default_outranks_the_text_default_on_one_category(ws: Tenant):
    symbol = ws.symbol("C")
    caps = ws.category("Capacitors", default_symbol_ref="Device:C")
    _patch(ws, caps["id"], default_symbol_id=symbol["id"])
    part_id = create_part(ws.session, "100n", category_id=caps["id"])
    ws.configure(part_id, value="100n")

    assert _doc(ws, part_id)["symbolIdStr"] == "PCM_SM_uncategorized:C"
    eda = _eda(ws, part_id)
    assert eda["symbol_source"] == "category"
    assert eda["symbol_ref_resolved"] == "PCM_SM_uncategorized:C"


def test_an_archived_hosted_default_falls_back_to_the_text_default(ws: Tenant):
    symbol = ws.symbol("C")
    caps = ws.category("Capacitors", default_symbol_ref="Device:C")
    _patch(ws, caps["id"], default_symbol_id=symbol["id"])
    part_id = create_part(ws.session, "100n", category_id=caps["id"])
    ws.configure(part_id, value="100n")
    assert ws.session.post(f"/api/eda/symbols/{symbol['id']}/archive").status_code == 200

    assert _doc(ws, part_id)["symbolIdStr"] == "Device:C"
    assert _eda(ws, part_id)["symbol_source"] == "category_text"


def test_a_subcategory_inherits_the_hosted_symbol(ws: Tenant):
    symbol = ws.symbol("C")
    caps = ws.category("Capacitors")
    ceramic = ws.category("Ceramic", parent_id=caps["id"])
    x7r = ws.category("X7R", parent_id=ceramic["id"])
    _patch(ws, caps["id"], default_symbol_id=symbol["id"])
    part_id = create_part(ws.session, "100n", category_id=x7r["id"])

    assert _doc(ws, part_id)["symbolIdStr"] == "PCM_SM_uncategorized:C"


def test_the_nearest_category_wins_even_with_only_text(ws: Tenant):
    """A leaf's `Device:C_Polarized` must not be overruled by a hosted
    non-polarised `C` on its root — nearest category that says anything
    wins, hosted-before-text applies only within one category."""
    symbol = ws.symbol("C")
    caps = ws.category("Capacitors")
    electrolytic = ws.category(
        "Electrolytic", parent_id=caps["id"], default_symbol_ref="Device:C_Polarized"
    )
    _patch(ws, caps["id"], default_symbol_id=symbol["id"])
    part_id = create_part(ws.session, "1000u", category_id=electrolytic["id"])
    ws.configure(part_id, value="1000u")

    assert _doc(ws, part_id)["symbolIdStr"] == "Device:C_Polarized"


def test_text_defaults_inherit_too(ws: Tenant):
    diodes = ws.category("Diodes", default_symbol_ref="Device:D")
    schottky = ws.category("Schottky", parent_id=diodes["id"])
    part_id = create_part(ws.session, "BAT54", category_id=schottky["id"])

    assert _doc(ws, part_id)["symbolIdStr"] == "Device:D"


def test_a_part_with_nothing_anywhere_is_still_not_offered(ws: Tenant):
    loose = ws.category("Loose")
    part_id = create_part(ws.session, "?", category_id=loose["id"])
    assert ws.kicad.get(_part(part_id)).status_code == 404
    eda = ws.session.get(f"/api/parts/{part_id}/eda").json()["data"]
    assert eda is None, "an unconfigured part still answers data: null over REST"


# ---------------------------------------------------------------------
# Footprint — the package map
# ---------------------------------------------------------------------


def _part_with_package(ws: Tenant, category_id: str, name: str, package: str | None) -> str:
    part_id = create_part(ws.session, name, category_id=category_id)
    if package is not None:
        _set_spec(ws, part_id, "package", package)
    return part_id


def test_capacitor_and_resistor_0402_resolve_to_different_footprints(ws: Tenant):
    """The owner's rule: each class keeps its own footprint (and 3D
    body) even where the pads are identical — the map is per category."""
    c_symbol = ws.symbol("C")
    r_symbol = ws.symbol("R")
    c_0402 = _footprint(ws, "C_0402_1005Metric")
    r_0402 = _footprint(ws, "R_0402_1005Metric")
    caps = ws.category("Capacitors")
    resistors = ws.category("Resistors")
    _patch(ws, caps["id"], default_symbol_id=c_symbol["id"])
    _patch(ws, resistors["id"], default_symbol_id=r_symbol["id"])
    _map(ws, caps["id"], "0402", c_0402["id"])
    _map(ws, resistors["id"], "0402", r_0402["id"])

    cap = _part_with_package(ws, caps["id"], "100n", "0402 (1005 Metric)")
    res = _part_with_package(ws, resistors["id"], "10k", "0402 (1005 Metric)")

    assert _footprint_of(ws, cap) == "PCM_SM_uncategorized:C_0402_1005Metric"
    assert _footprint_of(ws, res) == "PCM_SM_uncategorized:R_0402_1005Metric"
    assert _doc(ws, cap)["symbolIdStr"] == "PCM_SM_uncategorized:C"
    assert _doc(ws, res)["symbolIdStr"] == "PCM_SM_uncategorized:R"


def test_two_capacitors_share_one_symbol_and_the_mapped_footprint(ws: Tenant):
    """The KiCad HTTP library snapshot the plan asks for: one hosted
    capacitor symbol for both, each with the footprint its package maps
    to, and each still its own library entry."""
    library = ws.category("Canonical", library_slug="canonical")
    c_symbol = ws.symbol("C", category_id=library["id"])
    c_0402 = _footprint(ws, "C_0402_1005Metric", category_id=library["id"])
    c_0603 = _footprint(ws, "C_0603_1608Metric", category_id=library["id"])
    caps = ws.category("Capacitors")
    _patch(ws, caps["id"], default_symbol_id=c_symbol["id"])
    _map(ws, caps["id"], "0402", c_0402["id"])
    _map(ws, caps["id"], "0603", c_0603["id"])
    a = _part_with_package(ws, caps["id"], "C 100 nF 0402", "0402 (1005 Metric)")
    b = _part_with_package(ws, caps["id"], "C 1 uF 0603", "0603")

    listing = ws.kicad.get(_parts_in(caps["id"])).json()
    by_id = {row["id"]: row for row in listing}
    assert set(by_id) == {a, b}
    assert {row["symbolIdStr"] for row in listing} == {"PCM_SM_canonical:C"}
    assert by_id[a]["fields"]["footprint"] == {
        "value": "PCM_SM_canonical:C_0402_1005Metric",
        "visible": "False",
    }
    assert by_id[b]["fields"]["footprint"]["value"] == "PCM_SM_canonical:C_0603_1608Metric"
    # The detail document is the listing row.
    assert _doc(ws, a) == by_id[a]


def test_a_subcategory_inherits_the_map_and_the_nearest_entry_wins(ws: Tenant):
    ws.symbol("C")
    generic = _footprint(ws, "C_0402_1005Metric")
    tuned = _footprint(ws, "C_0402_tuned")
    c_0603 = _footprint(ws, "C_0603_1608Metric")
    caps = ws.category("Capacitors", default_symbol_ref="Device:C")
    ceramic = ws.category("Ceramic", parent_id=caps["id"])
    _map(ws, caps["id"], "0402", generic["id"])
    _map(ws, caps["id"], "0603", c_0603["id"])
    _map(ws, ceramic["id"], "0402", tuned["id"])

    p0402 = _part_with_package(ws, ceramic["id"], "a", "0402")
    p0603 = _part_with_package(ws, ceramic["id"], "b", "0603 (1608 Metric)")

    assert _footprint_of(ws, p0402) == "PCM_SM_uncategorized:C_0402_tuned"
    assert _footprint_of(ws, p0603) == "PCM_SM_uncategorized:C_0603_1608Metric"


def test_the_package_map_outranks_the_text_default(ws: Tenant):
    c_0402 = _footprint(ws, "C_0402_1005Metric")
    caps = ws.category(
        "Capacitors",
        default_symbol_ref="Device:C",
        default_footprint_ref="Capacitor_SMD:C_0805_2012Metric",
    )
    _map(ws, caps["id"], "0402", c_0402["id"])
    mapped = _part_with_package(ws, caps["id"], "a", "0402")
    unmapped = _part_with_package(ws, caps["id"], "b", "1206")
    no_package = _part_with_package(ws, caps["id"], "c", None)

    assert _footprint_of(ws, mapped) == "PCM_SM_uncategorized:C_0402_1005Metric"
    assert _footprint_of(ws, unmapped) == "Capacitor_SMD:C_0805_2012Metric"
    assert _footprint_of(ws, no_package) == "Capacitor_SMD:C_0805_2012Metric"


def test_the_parts_own_footprint_outranks_the_map(ws: Tenant):
    c_0402 = _footprint(ws, "C_0402_1005Metric")
    own = _footprint(ws, "C_0402_vendor")
    caps = ws.category("Capacitors", default_symbol_ref="Device:C")
    _map(ws, caps["id"], "0402", c_0402["id"])
    hosted = _part_with_package(ws, caps["id"], "a", "0402")
    ws.configure(hosted, footprint_id=own["id"], override_reason="test")
    external = _part_with_package(ws, caps["id"], "b", "0402")
    ws.configure(
        external,
        footprint_ref_external="Capacitor_SMD:C_0402_1005Metric",
        override_reason="test",
    )

    assert _footprint_of(ws, hosted) == "PCM_SM_uncategorized:C_0402_vendor"
    assert _footprint_of(ws, external) == "Capacitor_SMD:C_0402_1005Metric"
    assert _eda(ws, hosted)["footprint_source"] == "part"
    assert _eda(ws, external)["footprint_source"] == "part_external"


def test_an_archived_mapped_footprint_does_not_resolve(ws: Tenant):
    c_0402 = _footprint(ws, "C_0402_1005Metric")
    caps = ws.category(
        "Capacitors", default_symbol_ref="Device:C", default_footprint_ref="Capacitor_SMD:X"
    )
    _map(ws, caps["id"], "0402", c_0402["id"])
    part_id = _part_with_package(ws, caps["id"], "a", "0402")
    assert ws.session.post(f"/api/eda/footprints/{c_0402['id']}/archive").status_code == 200

    assert _footprint_of(ws, part_id) == "Capacitor_SMD:X"


def test_a_jedec_alias_list_finds_the_kicad_name(ws: Tenant):
    sma = _footprint(ws, "D_SMA")
    diodes = ws.category("Diodes", default_symbol_ref="Device:D")
    _map(ws, diodes["id"], "SMA", sma["id"])
    part_id = _part_with_package(ws, diodes["id"], "SS14", "DO-214AC, SMA")

    assert _footprint_of(ws, part_id) == "PCM_SM_uncategorized:D_SMA"


# ---------------------------------------------------------------------
# The part's EDA record — REST and MCP
# ---------------------------------------------------------------------


async def test_rest_and_mcp_report_where_each_slot_comes_from(ws: Tenant):
    c_symbol = ws.symbol("C")
    c_0402 = _footprint(ws, "C_0402_1005Metric")
    caps = ws.category("Capacitors")
    _patch(ws, caps["id"], default_symbol_id=c_symbol["id"])
    _map(ws, caps["id"], "0402", c_0402["id"])
    configured = _part_with_package(ws, caps["id"], "a", "0402 (1005 Metric)")
    ws.configure(configured, value="100n")
    bare = _part_with_package(ws, caps["id"], "b", "0402")

    rest = _eda(ws, configured)
    assert rest["symbol_source"] == "category"
    assert rest["symbol_ref_resolved"] == "PCM_SM_uncategorized:C"
    assert rest["footprint_source"] == "package_map"
    assert rest["footprint_ref_resolved"] == "PCM_SM_uncategorized:C_0402_1005Metric"
    assert rest["package_code"] == "0402"
    assert rest["symbol_id"] is None, "nothing was attached to the part"
    # The courtyard / file URL follow the footprint KiCad is given.
    assert rest["footprint_file_url"].startswith(f"/api/eda/files/{ws.workspace_id}/")

    async with mcp_session(_mint(ws.session)["token"]) as s:
        mcp_configured = await call(s, "get_part_eda", part_id=configured)
        mcp_bare = await call(s, "get_part_eda", part_id=bare)

    for key in (
        "symbol_source",
        "symbol_ref_resolved",
        "footprint_source",
        "footprint_ref_resolved",
        "package_code",
    ):
        assert mcp_configured[key] == rest[key], key
    # An unconfigured part inherits too, and MCP says so.
    assert mcp_bare["configured"] is False
    assert mcp_bare["symbol_source"] == "category"
    assert mcp_bare["footprint_source"] == "package_map"
    assert mcp_bare["symbol_ref"] == "PCM_SM_uncategorized:C"
    # pin/pad check now compares the two inherited hosted files.
    assert mcp_bare["pin_pad_check"]["symbol_ref"] == "PCM_SM_uncategorized:C"


async def test_sources_none_and_category_text(ws: Tenant):
    caps = ws.category(
        "Capacitors",
        default_symbol_ref="Device:C",
        default_footprint_ref="Capacitor_SMD:C_0402_1005Metric",
    )
    texty = _part_with_package(ws, caps["id"], "a", None)
    ws.configure(texty, value="x")
    loose = create_part(ws.session, "loose")
    ws.configure(loose, value="y")

    assert _eda(ws, texty)["symbol_source"] == "category_text"
    assert _eda(ws, texty)["footprint_source"] == "category_text"
    nothing = _eda(ws, loose)
    assert nothing["symbol_source"] == "none"
    assert nothing["footprint_source"] == "none"
    assert nothing["symbol_ref_resolved"] is None


# ---------------------------------------------------------------------
# Query budget
# ---------------------------------------------------------------------


def _count(ws: Tenant, engine, category_id: str, *, add: int, expect: int, package_spec: str):
    for index in range(add):
        part_id = create_part(ws.session, f"P{expect}-{index}", category_id=category_id)
        _set_spec(ws, part_id, "package", package_spec)
    with _QueryCounter(engine) as counter:
        r = ws.kicad.get(_parts_in(category_id))
    assert r.status_code == 200, r.text
    assert len(r.json()) == expect
    return counter.count


def test_inherited_defaults_do_not_add_a_query_per_part(ws: Tenant, engine):
    c_symbol = ws.symbol("C")
    c_0402 = _footprint(ws, "C_0402_1005Metric")
    caps = ws.category("Capacitors")
    ceramic = ws.category("Ceramic", parent_id=caps["id"])
    _patch(ws, caps["id"], default_symbol_id=c_symbol["id"])
    _map(ws, caps["id"], "0402", c_0402["id"])
    ws.kicad.get(_parts_in(ceramic["id"]))

    small = _count(ws, engine, ceramic["id"], add=2, expect=2, package_spec="0402")
    large = _count(ws, engine, ceramic["id"], add=18, expect=20, package_spec="0402")
    assert large <= small + 1, f"{large} queries for 20 parts vs {small} for 2"


# ---------------------------------------------------------------------
# Everything that asks "does this part have CAD?" agrees with KiCad
# ---------------------------------------------------------------------


async def test_find_parts_missing_eda_counts_inherited_slots(ws: Tenant):
    """An agent works from this list; reporting an inherited footprint as
    missing would send it to attach a per-part copy that outranks the
    package map."""
    c_symbol = ws.symbol("C")
    c_0402 = _footprint(ws, "C_0402_1005Metric")
    caps = ws.category("Capacitors", library_slug="caps")
    _patch(ws, caps["id"], default_symbol_id=c_symbol["id"])
    _map(ws, caps["id"], "0402", c_0402["id"])
    mapped = _part_with_package(ws, caps["id"], "mapped", "0402")
    unmapped = _part_with_package(ws, caps["id"], "unmapped", "1206")

    async with mcp_session(_mint(ws.session)["token"]) as s:
        missing_fp = await call(s, "find_parts_missing_eda", kind="footprint")
        missing_sym = await call(s, "find_parts_missing_eda", kind="symbol")
        part = await call(s, "get_part", id_or_mpn=mapped)

    missing_fp_ids = {row["id"] for row in missing_fp["parts"]}
    assert unmapped in missing_fp_ids
    assert mapped not in missing_fp_ids
    assert {mapped, unmapped}.isdisjoint({row["id"] for row in missing_sym["parts"]})
    assert part["eda"]["has_footprint"] is True


def test_part_policy_sees_an_inherited_symbol(ws: Tenant):
    symbol = ws.symbol("C")
    caps = ws.category("Capacitors")
    ceramic = ws.category("Ceramic", parent_id=caps["id"])
    _patch(ws, caps["id"], default_symbol_id=symbol["id"])
    r = ws.session.put("/api/part-policy", json={"rules": [{"field": "eda.symbol"}]})
    assert r.status_code == 200, r.text

    v = ws.session.post(
        "/api/parts/validate", json={"mpn": "INH-1", "category_id": ceramic["id"]}
    ).json()["data"]
    # The parametric category's built-in `package` item is not this rule.
    assert [m for m in v["missing"] if m["rule_id"] != "builtin:parametric_spec"] == []
    part_id = create_part(ws.session, "inh", mpn="INH-1", category_id=ceramic["id"])
    _set_spec(ws, part_id, "package", "0402")
    status = ws.session.get(f"/api/parts/{part_id}/policy-status").json()["data"]
    assert status["complete"] is True
