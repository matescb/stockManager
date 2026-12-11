"""The `footprint-collapse` job — parametric CAD plan Phase 3 item 9.

A part's own footprint (hosted vendor file or typed stock ref) hides the
category package map. The job clears it so the map answers — but only
where the pads agree within a tolerance; everything else is FLAGGED and
left alone, and the report says why.

The happy path is checked through the KiCad document, because "the
column is NULL" is not the claim — "KiCad gets the canonical footprint"
is.
"""
from __future__ import annotations

import csv
import io
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.domain.audit.models import AuditLog
from app.domain.eda.footprint_collapse import (
    AUDIT_ACTION,
    CLEARED,
    CSV_COLUMNS,
    FLAGGED,
    SKIPPED,
    WOULD_CLEAR,
    _apply,
    collapse_candidates,
    run_footprint_collapse,
)
from app.domain.eda.models import (
    EdaDatafile,
    EdaFootprint,
    EdaFootprintModel,
    PartEda,
    PinPadAcceptance,
)
from app.main import app
from tests._factories import create_part, signup_user

# Pad sets: (half pitch, pad width, pad height) in mm.
C0402 = (0.48, 0.56, 0.62)
C0402_VENDOR = (0.50, 0.60, 0.60)  # same land pattern, another hand
C0603 = (0.775, 0.75, 0.90)


def _fp_text(name: str, pads: tuple[float, float, float], *, count: int = 2) -> str:
    x, w, h = pads
    lines = [
        f'  (pad "1" smd roundrect (at {-x} 0) (size {w} {h}) (layers "F.Cu"))',
        f'  (pad "2" smd roundrect (at {x} 0) (size {w} {h}) (layers "F.Cu"))',
        '  (pad "3" smd rect (at 0 1) (size 0.3 0.3) (layers "F.Cu"))',
    ][:count]
    body = "\n".join(lines)
    return f'(footprint "{name}" (layer "F.Cu")\n{body}\n)\n'


class Tenant:
    def __init__(self, db) -> None:
        self.db = db
        self.session = TestClient(app)
        signed_up = signup_user(self.session, email=f"u-{uuid.uuid4().hex[:8]}@example.com")
        self.workspace_id = uuid.UUID(signed_up.json()["data"]["workspace_id"])
        token = self.session.post(
            "/api/tokens", json={"label": f"kicad {uuid.uuid4().hex[:6]}", "read_only": True}
        ).json()["data"]["token"]
        self.kicad = TestClient(app)
        self.kicad.headers["Authorization"] = f"Token {token}"

    def category(self, name: str, **extra) -> dict:
        r = self.session.post("/api/categories", json={"name": name, **extra})
        assert r.status_code in (200, 201), r.text
        return r.json()["data"]

    def footprint(self, name: str, pads=C0402, *, count: int = 2, category_id=None) -> dict:
        data = {"category_id": category_id} if category_id else {}
        r = self.session.post(
            "/api/eda/footprints",
            files={
                "file": (
                    f"{name}.kicad_mod",
                    _fp_text(name, pads, count=count).encode(),
                    "application/octet-stream",
                )
            },
            data=data,
        )
        assert r.status_code in (200, 201), r.text
        return r.json()["data"]

    def map(self, category_id: str, package: str, footprint_id: str) -> None:
        r = self.session.put(
            f"/api/categories/{category_id}/package-footprints/{package}",
            json={"footprint_id": footprint_id},
        )
        assert r.status_code in (200, 201), r.text

    def part(self, name: str, category_id: str, package: str | None = "0402 (1005 Metric)") -> str:
        part_id = create_part(self.session, name=name, category_id=category_id)
        if package is not None:
            r = self.session.post(
                "/api/custom-fields",
                json={
                    "object_type": "part",
                    "object_id": part_id,
                    "key": "package",
                    "value": package,
                },
            )
            assert r.status_code in (200, 201), r.text
        return part_id

    def configure(self, part_id: str, **body) -> None:
        # The fixture plants the per-part footprints this job exists to
        # collapse, so it overrides the parametric-category enforcement
        # (plan item 11) the way an operator would have to.
        body.setdefault("override_reason", "fixture: legacy per-part footprint")
        r = self.session.put(f"/api/parts/{part_id}/eda", json=body)
        assert r.status_code == 200, r.text

    def kicad_footprint(self, part_id: str) -> str | None:
        r = self.kicad.get(f"/kicad-api/v1/parts/{part_id}.json")
        assert r.status_code == 200, r.text
        return r.json()["fields"].get("footprint", {}).get("value")

    def config(self, part_id: str) -> PartEda:
        return self.db.execute(
            select(PartEda)
            .where(PartEda.part_id == uuid.UUID(part_id))
            .where(PartEda.workspace_id == self.workspace_id)
        ).scalar_one()


@pytest.fixture
def ws(db) -> Tenant:
    return Tenant(db)


@pytest.fixture
def other(db) -> Tenant:
    return Tenant(db)


def _capacitors(ws: Tenant) -> tuple[dict, dict]:
    """A `Capacitors` root mapping 0402 to the canonical C footprint, and
    a `Ceramic` leaf that inherits the map."""
    library = ws.category("Canonical", library_slug="canonical")
    canonical = ws.footprint("C_0402_1005Metric", C0402, category_id=library["id"])
    caps = ws.category("Capacitors", default_symbol_ref="Device:C")
    ws.map(caps["id"], "0402", canonical["id"])
    ceramic = ws.category("Ceramic", parent_id=caps["id"])
    return ceramic, canonical


def _vendor_part(ws: Tenant, pads=C0402_VENDOR, *, count: int = 2, name: str = "100n") -> str:
    ceramic, _ = _capacitors(ws)
    part_id = ws.part(name, ceramic["id"])
    vendor = ws.footprint(f"CAP_{uuid.uuid4().hex[:6]}", pads, count=count)
    ws.configure(part_id, footprint_id=vendor["id"])
    return part_id


def _report(**kwargs) -> tuple[int, list[dict]]:
    stream = io.StringIO()
    count = run_footprint_collapse(stream=stream, **kwargs)
    return count, list(csv.DictReader(io.StringIO(stream.getvalue())))


def _audit_rows(db) -> list[AuditLog]:
    return list(db.execute(select(AuditLog).where(AuditLog.action == AUDIT_ACTION)).scalars())


# ---------------------------------------------------------------------
# The happy path
# ---------------------------------------------------------------------


def test_the_part_footprint_hides_the_map_before_the_job(ws: Tenant):
    part_id = _vendor_part(ws)
    assert ws.kicad_footprint(part_id).startswith("PCM_SM_uncategorized:CAP_")


def test_dry_run_reports_the_geometry_diff_and_writes_nothing(ws: Tenant, db):
    part_id = _vendor_part(ws)

    count, rows = _report(db=db, apply=False)

    assert count == 1
    (row,) = rows
    assert list(row) == list(CSV_COLUMNS)
    assert row["action"] == WOULD_CLEAR
    assert row["old_kind"] == "hosted"
    assert row["old_footprint"].startswith("PCM_SM_uncategorized:CAP_")
    assert row["new_footprint"] == "PCM_SM_canonical:C_0402_1005Metric"
    assert row["package"] == "0402 (1005 Metric)"
    assert row["geometry"] == "compared"
    assert (row["pads_old"], row["pads_new"]) == ("2", "2")
    assert float(row["max_pad_size_delta_mm"]) == pytest.approx(0.04)
    assert float(row["max_pad_position_delta_mm"]) == pytest.approx(0.02)
    db.flush()
    assert ws.config(part_id).footprint_id is not None
    assert _audit_rows(db) == []


def test_apply_hands_the_part_to_the_package_map(ws: Tenant, db):
    part_id = _vendor_part(ws)

    count, rows = _report(db=db, apply=True)

    assert count == 1
    assert rows[0]["action"] == CLEARED
    assert ws.config(part_id).footprint_id is None
    assert ws.kicad_footprint(part_id) == "PCM_SM_canonical:C_0402_1005Metric"
    (audit,) = _audit_rows(db)
    assert audit.workspace_id == ws.workspace_id
    assert [str(t) for t in audit.target_ids] == [part_id]


def test_a_second_run_finds_nothing(ws: Tenant, db):
    _vendor_part(ws)
    assert _report(db=db, apply=True)[0] == 1
    assert _report(db=db, apply=True) == (0, [])


def test_the_vendor_footprint_row_survives(ws: Tenant, db):
    _vendor_part(ws)
    _report(db=db, apply=True)
    names = db.execute(
        select(EdaFootprint.name)
        .where(EdaFootprint.workspace_id == ws.workspace_id)
        .where(EdaFootprint.archived_at.is_(None))
    ).scalars()
    assert len(list(names)) == 2


# ---------------------------------------------------------------------
# Flagged, not changed
# ---------------------------------------------------------------------


def test_a_pad_delta_over_the_tolerance_is_flagged_and_kept(ws: Tenant, db):
    part_id = _vendor_part(ws, pads=C0603)

    count, rows = _report(db=db, apply=True)

    assert count == 0
    assert rows[0]["action"] == FLAGGED
    assert "exceeds 0.15" in rows[0]["detail"]
    assert ws.config(part_id).footprint_id is not None
    assert _audit_rows(db) == []


def test_the_tolerance_is_an_option(ws: Tenant, db):
    _vendor_part(ws)
    count, rows = _report(db=db, apply=False, tolerance=0.01)
    assert count == 0
    assert rows[0]["action"] == FLAGGED


def test_a_different_pad_count_is_flagged(ws: Tenant, db):
    part_id = _vendor_part(ws, pads=C0402, count=3)

    count, rows = _report(db=db, apply=True)

    assert count == 0
    assert rows[0]["action"] == FLAGGED
    assert (rows[0]["pads_old"], rows[0]["pads_new"]) == ("3", "2")
    assert rows[0]["max_pad_size_delta_mm"] == ""
    assert ws.config(part_id).footprint_id is not None


# ---------------------------------------------------------------------
# External stock refs: geometry unknown
# ---------------------------------------------------------------------


def _external_part(ws: Tenant, ref: str) -> str:
    ceramic, _ = _capacitors(ws)
    part_id = ws.part("100n", ceramic["id"])
    ws.configure(part_id, footprint_ref_external=ref)
    return part_id


def test_an_external_ref_is_flagged_as_geometry_unknown(ws: Tenant, db):
    part_id = _external_part(ws, "Capacitor_SMD:C_0402_1005Metric")

    count, rows = _report(db=db, apply=True)

    assert count == 0
    assert rows[0]["old_kind"] == "external"
    assert rows[0]["geometry"] == "unknown"
    assert rows[0]["action"] == FLAGGED
    assert "--trust-stock-names" in rows[0]["detail"]
    assert ws.config(part_id).footprint_ref_external == "Capacitor_SMD:C_0402_1005Metric"


def test_trust_stock_names_clears_a_matching_external_ref(ws: Tenant, db):
    part_id = _external_part(ws, "Capacitor_SMD:C_0402_1005Metric")

    count, rows = _report(db=db, apply=True, trust_stock_names=True)

    assert count == 1
    assert rows[0]["action"] == CLEARED
    assert ws.config(part_id).footprint_ref_external is None
    assert ws.kicad_footprint(part_id) == "PCM_SM_canonical:C_0402_1005Metric"


def test_trust_stock_names_never_clears_a_differing_name(ws: Tenant, db):
    """A resistor footprint on a capacitor is not "the same 0402"; the
    owner rule keeps every class on its own footprint."""
    part_id = _external_part(ws, "Resistor_SMD:R_0402_1005Metric")

    count, rows = _report(db=db, apply=True, trust_stock_names=True)

    assert count == 0
    assert rows[0]["action"] == FLAGGED
    assert ws.config(part_id).footprint_ref_external == "Resistor_SMD:R_0402_1005Metric"


# ---------------------------------------------------------------------
# What goes stale
# ---------------------------------------------------------------------


def test_fitted_placements_and_pin_pad_acceptances_are_listed(ws: Tenant, db):
    part_id = _vendor_part(ws)
    old = db.get(EdaFootprint, ws.config(part_id).footprint_id)
    datafile = EdaDatafile(
        workspace_id=ws.workspace_id, kind="step", name="CAP.step", sha256="a" * 64, size_bytes=1
    )
    db.add(datafile)
    db.flush()
    db.add(
        EdaFootprintModel(
            workspace_id=ws.workspace_id,
            footprint_id=old.id,
            datafile_id=datafile.id,
            placement={"offset": [0, 0, 0], "rotate": [-90, 0, 0], "scale": [1, 1, 1]},
        )
    )
    db.add(
        PinPadAcceptance(
            workspace_id=ws.workspace_id,
            part_id=uuid.UUID(part_id),
            symbol_sha256="b" * 64,
            footprint_sha256=old.sha256,
            finding_kind="pad_without_pin",
            number="3",
            finding_class="mechanical",
        )
    )
    db.flush()

    _, rows = _report(db=db, apply=False)

    assert rows[0]["stale_model_placements"] == "CAP.step"
    assert rows[0]["stale_pin_pad_acceptances"] == "1"


# ---------------------------------------------------------------------
# What it will not touch
# ---------------------------------------------------------------------


def test_a_part_whose_package_does_not_map_is_not_listed(ws: Tenant, db):
    ceramic, _ = _capacitors(ws)
    no_package = ws.part("no package", ceramic["id"], package=None)
    unmapped = ws.part("0805", ceramic["id"], package="0805 (2012 Metric)")
    for part_id in (no_package, unmapped):
        ws.configure(part_id, footprint_id=ws.footprint(f"V_{uuid.uuid4().hex[:6]}")["id"])

    assert _report(db=db, apply=True) == (0, [])


def test_an_archived_own_footprint_is_not_listed(ws: Tenant, db):
    part_id = _vendor_part(ws)
    footprint_id = ws.config(part_id).footprint_id
    r = ws.session.post(f"/api/eda/footprints/{footprint_id}/archive")
    assert r.status_code == 200, r.text

    assert _report(db=db, apply=False) == (0, [])


def test_a_config_changed_after_the_read_is_skipped(ws: Tenant, db):
    part_id = _vendor_part(ws)
    candidates = collapse_candidates(db)
    ws.configure(part_id, footprint_ref_external="Capacitor_SMD:C_0402_1005Metric")

    (outcome,) = _apply(db, candidates)

    assert outcome.action == SKIPPED
    assert ws.config(part_id).footprint_ref_external == "Capacitor_SMD:C_0402_1005Metric"


def test_workspace_isolation(ws: Tenant, other: Tenant, db):
    mine = _vendor_part(ws)
    theirs = _vendor_part(other)

    count, rows = _report(db=db, apply=True, workspace_id=ws.workspace_id)

    assert count == 1
    assert [r["part_id"] for r in rows] == [mine]
    assert other.config(theirs).footprint_id is not None
    (audit,) = _audit_rows(db)
    assert audit.workspace_id == ws.workspace_id


def test_an_unknown_workspace_is_refused(db):
    with pytest.raises(LookupError):
        run_footprint_collapse(db, workspace_id=uuid.uuid4(), stream=io.StringIO())


# ---------------------------------------------------------------------
# Polarity: same copper, but the canonical footprint marks pad 1
# ---------------------------------------------------------------------


def _diode_symbol(ws: Tenant, name: str, pin1: str, pin2: str) -> dict:
    text = (
        f'(symbol "{name}" (property "Reference" "D" (at 0 0 0)) '
        f'(symbol "{name}_1_1" '
        f'(pin passive line (at -3.81 0 0) (length 2.54) (name "{pin1}") (number "1")) '
        f'(pin passive line (at 3.81 0 180) (length 2.54) (name "{pin2}") (number "2"))))'
    )
    r = ws.session.post(
        "/api/eda/symbols",
        files={"file": (f"{name}.kicad_sym", text.encode(), "application/octet-stream")},
    )
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]


def _schottky_part(ws: Tenant, name: str, symbol: dict | None) -> str:
    leaf = next(
        (c for c in ws.session.get("/api/categories").json()["data"] if c["name"] == "Schottky"),
        None,
    )
    if leaf is None:
        library = ws.category("Canonical", library_slug="canonical")
        canonical = ws.footprint("D_SOD-123", C0402, category_id=library["id"])
        diodes = ws.category("Diodes")
        ws.map(diodes["id"], "0402", canonical["id"])
        leaf = ws.category("Schottky", parent_id=diodes["id"])
    part_id = ws.part(name, leaf["id"])
    vendor = ws.footprint(f"SOD_{uuid.uuid4().hex[:6]}", C0402_VENDOR)
    body = {"footprint_id": vendor["id"]}
    if symbol is not None:
        body["symbol_id"] = symbol["id"]
    ws.configure(part_id, **body)
    return part_id


def test_a_diode_whose_symbol_puts_the_anode_on_pin_1_is_flagged(ws: Tenant, db):
    """SnapEDA-style symbol: pin 1 = A, pin 2 = K, with a vendor footprint
    whose silkscreen marks pad 2. The canonical footprint has the same
    copper but marks pad 1: clearing it would assemble the diode reversed."""
    reversed_ = _schottky_part(ws, "BAT54 vendor", _diode_symbol(ws, "BAT54_sym", "A", "K"))
    kicad_way = _schottky_part(ws, "SS14 vendor", _diode_symbol(ws, "SS14_sym", "K", "A"))
    no_symbol = _schottky_part(ws, "B5819", None)

    _, rows = _report(db=db, apply=False)
    by_part = {row["part_id"]: row for row in rows}
    assert by_part[reversed_]["action"] == FLAGGED
    assert "cathode" in by_part[reversed_]["detail"]
    assert by_part[kicad_way]["action"] == WOULD_CLEAR
    assert by_part[no_symbol]["action"] == WOULD_CLEAR


def test_a_non_polarised_part_is_not_affected_by_the_polarity_rule(ws: Tenant, db):
    part_id = _vendor_part(ws)
    _, rows = _report(db=db, apply=False)
    assert {row["part_id"]: row["action"] for row in rows}[part_id] == WOULD_CLEAR
