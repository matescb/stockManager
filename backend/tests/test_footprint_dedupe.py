"""The `footprint-dedupe` job (parametric CAD plan item 10).

Rows are created directly (bytes stored, row inserted) rather than
through the upload route: the upload route refuses to mint the twins this
job exists to fold (plan item 12, `test_eda_upload_twin.py`).
"""
from __future__ import annotations

import csv
import io
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.cli.run_job import JOBS
from app.domain.audit.models import AuditLog
from app.domain.categories.models import CategoryPackageFootprint, PartCategory
from app.domain.eda import storage
from app.domain.eda.footprint_dedupe import AUDIT_ACTIONS, run_footprint_dedupe
from app.domain.eda.models import EdaFootprint, EdaSymbol, PartEda, PinPadAcceptance
from app.domain.workspaces.models import Workspace
from app.main import app
from tests._factories import create_part, signup_user

R_MODEL = "${KICAD9_3DMODEL_DIR}/Resistor_SMD.3dshapes/R_0402_1005Metric.wrl"
C_MODEL = "${KICAD9_3DMODEL_DIR}/Capacitor_SMD.3dshapes/C_0402_1005Metric.wrl"


def footprint_text(name: str, *, dx: float = 0.0, model: str | None = R_MODEL) -> str:
    pads = (
        f'(pad "1" smd roundrect (at {-0.48 + dx} 0) (size 0.56 0.62) '
        '(layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25)) '
        f'(pad "2" smd roundrect (at {0.48 + dx} 0) (size 0.56 0.62) '
        '(layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25))'
    )
    models = f' (model "{model}")' if model else ""
    return f'(footprint "{name}" (layer "F.Cu") (descr "{name}") {pads}{models})'


def symbol_text(name: str, ref: str = "R") -> str:
    return (
        f'(symbol "{name}" (property "Reference" "{ref}" (at 0 0 0)) '
        f'(symbol "{name}_1_1" '
        '(pin passive line (at 0 1 270) (length 1) (name "~") (number "1")) '
        '(pin passive line (at 0 -1 90) (length 1) (name "~") (number "2"))))'
    )


class Tenant:
    def __init__(self, db) -> None:
        self.db = db
        self.session = TestClient(app)
        signed = signup_user(self.session, email=f"u-{uuid.uuid4().hex[:8]}@example.com")
        self.ws = db.get(Workspace, uuid.UUID(signed.json()["data"]["workspace_id"]))

    def category(self, name: str) -> uuid.UUID:
        r = self.session.post("/api/categories", json={"name": name})
        assert r.status_code in (200, 201), r.text
        return uuid.UUID(r.json()["data"]["id"])

    def entry(self, Model, text: str, name: str, *, source="snapeda", category_id=None):
        kind = storage.FOOTPRINT_KIND if Model is EdaFootprint else storage.SYMBOL_KIND
        data = text.encode()
        sha, size = storage.store(self.ws.id, data, kind=kind)
        row = Model(
            workspace_id=self.ws.id, name=name, sha256=sha, size_bytes=size,
            source=source, category_id=category_id,
        )
        self.db.add(row)
        self.db.flush()
        return row

    def footprint(self, name: str, **kw) -> EdaFootprint:
        model = kw.pop("model", R_MODEL)
        dx = kw.pop("dx", 0.0)
        return self.entry(EdaFootprint, footprint_text(name, dx=dx, model=model), name, **kw)

    def symbol(self, name: str, ref: str = "R", **kw) -> EdaSymbol:
        return self.entry(EdaSymbol, symbol_text(name, ref), name, **kw)

    def part(self, name: str, category_id, **eda) -> uuid.UUID:
        part_id = create_part(self.session, name=name, category_id=str(category_id))
        body = {k: str(v) for k, v in eda.items()}
        # Legacy per-part entries are what the job folds; plant them past
        # the parametric-category enforcement (plan item 11).
        body["override_reason"] = "fixture: legacy per-part entry"
        r = self.session.put(f"/api/parts/{part_id}/eda", json=body)
        assert r.status_code == 200, r.text
        return uuid.UUID(part_id)

    def config(self, part_id) -> PartEda:
        return self.db.execute(
            select(PartEda).where(PartEda.part_id == part_id)
        ).scalar_one()


@pytest.fixture
def ws(db) -> Tenant:
    return Tenant(db)


def _run(db, ws: Tenant, *, apply=False, symbols=False):
    out = io.StringIO()
    count = run_footprint_dedupe(
        db, apply=apply, workspace_id=ws.ws.id, symbols=symbols, stream=out
    )
    return count, list(csv.DictReader(io.StringIO(out.getvalue())))


def _resistor_pair(ws: Tenant):
    resistors = ws.category("Resistors")
    a = ws.footprint("0402")
    b = ws.footprint("R_0402_1005Metric")  # another file, the same copper
    p1 = ws.part("R 10k", resistors, footprint_id=b.id)
    p2 = ws.part("R 1M", resistors, footprint_id=b.id)
    p3 = ws.part("R 0R", resistors, footprint_id=a.id)
    return resistors, a, b, (p1, p2, p3)


def test_dry_run_reports_the_group_and_writes_nothing(db, ws):
    _, a, b, (_, _, p3) = _resistor_pair(ws)
    count, rows = _run(db, ws)
    assert count == 1
    roles = {(r["role"], r["entry_name"], r["action"]) for r in rows}
    assert ("keeper", "R_0402_1005Metric", "keep") in roles  # most parts use it
    assert ("duplicate", "0402", "would_archive") in roles
    repoints = [r for r in rows if r["role"] == "repoint"]
    assert [(r["target_type"], r["target_name"]) for r in repoints] == [("part", "R 0R")]
    assert all(r["class"] == "resistor" for r in rows)
    db.expire_all()
    assert db.get(EdaFootprint, a.id).archived_at is None
    assert ws.config(p3).footprint_id == a.id


def test_apply_repoints_parts_and_package_maps_and_archives(db, ws):
    resistors, a, b, (_, _, p3) = _resistor_pair(ws)
    db.add(CategoryPackageFootprint(
        workspace_id=ws.ws.id, category_id=resistors, package="0402", footprint_id=a.id
    ))
    db.flush()
    count, rows = _run(db, ws, apply=True)
    assert count == 1
    db.expire_all()
    assert db.get(EdaFootprint, a.id).archived_at is not None
    assert db.get(EdaFootprint, b.id).archived_at is None
    assert ws.config(p3).footprint_id == b.id
    mapped = db.execute(
        select(CategoryPackageFootprint.footprint_id)
        .where(CategoryPackageFootprint.workspace_id == ws.ws.id)
    ).scalar_one()
    assert mapped == b.id
    audit = db.execute(
        select(AuditLog).where(AuditLog.action == AUDIT_ACTIONS["footprint"])
    ).scalar_one()
    assert audit.workspace_id == ws.ws.id
    assert "archived=1" in audit.comment
    # A second run finds nothing.
    assert _run(db, ws, apply=True)[0] == 0


def test_a_capacitor_and_a_resistor_footprint_are_never_one_group(db, ws):
    resistors, capacitors = ws.category("Resistors"), ws.category("Capacitors")
    r = ws.footprint("R_0402", model=None)
    c = ws.footprint("C_0402", model=None)
    ws.part("R 10k", resistors, footprint_id=r.id)
    ws.part("C 100n", capacitors, footprint_id=c.id)
    count, rows = _run(db, ws, apply=True)
    assert count == 0
    assert rows == []


def test_a_different_3d_model_is_a_different_entry(db, ws):
    resistors = ws.category("Resistors")
    a = ws.footprint("R_a", model=R_MODEL)
    b = ws.footprint("R_b", model=C_MODEL)
    ws.part("R 1", resistors, footprint_id=a.id)
    ws.part("R 2", resistors, footprint_id=b.id)
    assert _run(db, ws)[0] == 0


def test_a_canonical_entry_is_the_keeper_even_when_fewer_parts_use_it(db, ws):
    resistors = ws.category("Resistors")
    vendor = ws.footprint("0402 (2)")
    canonical = ws.footprint("R_0402_1005Metric", source="canonical", category_id=resistors)
    for n in range(3):
        ws.part(f"R {n}", resistors, footprint_id=vendor.id)
    _, rows = _run(db, ws)
    keeper = next(r for r in rows if r["role"] == "keeper")
    assert keeper["entry_id"] == str(canonical.id)
    assert sum(r["role"] == "repoint" for r in rows) == 3


def test_unclassified_twins_are_listed_and_left_alone(db, ws):
    a = ws.footprint("x1")
    b = ws.footprint("x2")
    count, rows = _run(db, ws, apply=True)
    assert count == 0
    assert {r["entry_id"] for r in rows if r["role"] == "skipped"} == {str(a.id), str(b.id)}
    db.expire_all()
    assert db.get(EdaFootprint, a.id).archived_at is None


def test_another_workspace_is_never_read_or_touched(db, ws):
    other = Tenant(db)
    resistors = ws.category("Resistors")
    mine = ws.footprint("R_0402")
    ws.part("R 1", resistors, footprint_id=mine.id)
    other_cat = other.category("Resistors")
    theirs = other.footprint("R_0402_x")
    other.part("R 2", other_cat, footprint_id=theirs.id)
    assert _run(db, ws, apply=True)[0] == 0
    db.expire_all()
    assert db.get(EdaFootprint, theirs.id).archived_at is None


def test_pin_pad_acceptances_follow_the_footprint(db, ws):
    _, a, b, (_, _, p3) = _resistor_pair(ws)
    acc = PinPadAcceptance(
        workspace_id=ws.ws.id, part_id=p3, symbol_sha256="s" * 64,
        footprint_sha256=a.sha256, finding_kind="pad_without_pin", number="3",
        finding_class="mechanical",
    )
    db.add(acc)
    db.flush()
    _, rows = _run(db, ws, apply=True)
    assert any(r["target_type"] == "pin_pad_acceptance" for r in rows)
    db.expire_all()
    assert db.get(PinPadAcceptance, acc.id).footprint_sha256 == b.sha256


def test_symbols_mode_folds_symbols_and_category_defaults(db, ws):
    resistors = ws.category("Resistors")
    keep = ws.symbol("R", source="canonical", category_id=resistors)
    dup = ws.symbol("R_10k_0402")
    cap = ws.symbol("C_100n", ref="C")
    category = db.get(PartCategory, resistors)
    category.default_symbol_id = dup.id
    p = ws.part("R 10k", resistors, symbol_id=dup.id)
    capacitors = ws.category("Capacitors")
    ws.part("C 100n", capacitors, symbol_id=cap.id)
    db.flush()
    count, rows = _run(db, ws, apply=True, symbols=True)
    assert count == 1
    db.expire_all()
    assert ws.config(p).symbol_id == keep.id
    assert db.get(PartCategory, resistors).default_symbol_id == keep.id
    assert db.get(EdaSymbol, dup.id).archived_at is not None
    assert db.get(EdaSymbol, cap.id).archived_at is None
    assert db.execute(
        select(AuditLog).where(AuditLog.action == AUDIT_ACTIONS["symbol"])
    ).scalar_one()


def test_the_job_is_registered_as_operator_run_with_symbols_flag():
    job = JOBS["footprint-dedupe"]
    assert job.takes_options
    assert job.extra_flags == ("symbols",)
    # It repoints references in place: the CSV is the only record.
    assert job.requires_report


def test_an_origin_offset_is_not_the_same_land_pattern(db, ws):
    """A board keeps a footprint's anchor on "update from library": a
    pin-1 origin folded into a centred one would move the copper."""
    resistors = ws.category("Resistors")
    a = ws.footprint("R_0402")
    b = ws.footprint("R_0402_pin1_origin", dx=0.48)
    ws.part("R 1", resistors, footprint_id=a.id)
    ws.part("R 2", resistors, footprint_id=b.id)
    assert _run(db, ws, apply=True)[0] == 0


def _canonical_symbol(ws: Tenant, name: str, category_id, text: bytes | None = None):
    from tests.test_geometry_signature import KICAD_SYMBOLS

    row = ws.entry(
        EdaSymbol, (text or KICAD_SYMBOLS[name]).decode(), name, source="canonical",
        category_id=category_id,
    )
    category = ws.db.get(PartCategory, category_id)
    category.default_symbol_id = row.id
    ws.db.flush()
    return row


def _sub(ws: Tenant, parent_name: str, *leaves: str) -> list[uuid.UUID]:
    parent = ws.category(parent_name)
    out = []
    for leaf in leaves:
        r = ws.session.post("/api/categories", json={"name": leaf, "parent_id": str(parent)})
        assert r.status_code in (200, 201), r.text
        out.append(uuid.UUID(r.json()["data"]["id"]))
    return out


def test_symbols_mode_never_merges_the_canonical_capacitors_or_diodes(db, ws):
    """The prod rollout: the canonical seed wired C to Ceramic and
    C_Polarized to Electrolytic, D / D_Schottky / D_Zener / LED to their
    leaves. Their pins are identical pairwise; their drawings are not."""
    ceramic, electrolytic = _sub(ws, "Capacitors", "Ceramic", "Electrolytic")
    rect, schottky, zener, led = _sub(ws, "Diodes", "Rectifier", "Schottky", "Zener", "LED")
    pairs = [
        ("C", ceramic), ("C_Polarized", electrolytic), ("D", rect),
        ("D_Schottky", schottky), ("D_Zener", zener), ("LED", led),
    ]
    rows = {name: _canonical_symbol(ws, name, cat) for name, cat in pairs}
    count, report = _run(db, ws, apply=True, symbols=True)
    assert count == 0
    assert report == []
    db.expire_all()
    for name, cat in pairs:
        assert db.get(EdaSymbol, rows[name].id).archived_at is None
        assert db.get(PartCategory, cat).default_symbol_id == rows[name].id


def test_two_canonical_entries_are_never_one_group(db, ws):
    """Even if a signature missed what tells two canonical entries apart
    (here: the same bytes under two canonical names), neither is archived."""
    from tests.test_geometry_signature import KICAD_SYMBOLS

    ceramic, film = _sub(ws, "Capacitors", "Ceramic", "Film")
    a = _canonical_symbol(ws, "C", ceramic)
    b = _canonical_symbol(ws, "C_copy", film, text=KICAD_SYMBOLS["C"])
    count, rows = _run(db, ws, apply=True, symbols=True)
    assert count == 0
    skipped = {r["entry_id"]: r["detail"] for r in rows if r["role"] == "skipped"}
    assert set(skipped) == {str(a.id), str(b.id)}
    assert all("two canonical" in d for d in skipped.values())


def test_a_category_without_a_class_noun_never_merges_r_and_c(db, ws):
    """`Passives` names no class: a resistor and a capacitor footprint
    filed there share `other:passives`, so twins there are only listed."""
    passives = ws.category("Passives")
    r = ws.footprint("R_0402_custom", model=None)
    c = ws.footprint("C_0402_custom", model=None)
    ws.part("R 10k", passives, footprint_id=r.id)
    ws.part("C 100n", passives, footprint_id=c.id)
    count, rows = _run(db, ws, apply=True)
    assert count == 0
    assert {r_["entry_id"] for r_ in rows if r_["role"] == "skipped"} == {str(r.id), str(c.id)}
    db.expire_all()
    assert db.get(EdaFootprint, r.id).archived_at is None
    assert db.get(EdaFootprint, c.id).archived_at is None


def test_entry_names_stating_different_classes_are_never_one_group(db, ws):
    resistors = ws.category("Resistors")
    r = ws.footprint("R_0402_a", model=None)
    c = ws.footprint("C_0402_misfiled", model=None)
    ws.part("R 1", resistors, footprint_id=r.id)
    ws.part("R 2", resistors, footprint_id=c.id)
    count, rows = _run(db, ws, apply=True)
    assert count == 0
    assert all("different classes" in r_["detail"] for r_ in rows if r_["role"] == "skipped")


def test_a_polarised_two_pad_pattern_is_never_merged(db, ws):
    """Two SOD-123 files with the same copper may mark opposite pads as
    the cathode; merging them reverses the diode at assembly."""
    (schottky,) = _sub(ws, "Diodes", "Schottky")
    a = ws.footprint("SOD-123_vendor_a", model=None)
    b = ws.footprint("SOD-123_vendor_b", model=None)
    ws.part("BAT54", schottky, footprint_id=a.id)
    ws.part("SS14", schottky, footprint_id=b.id)
    count, rows = _run(db, ws, apply=True)
    assert count == 0
    assert all("polarised" in r_["detail"] for r_ in rows if r_["role"] == "skipped")


@pytest.mark.parametrize(
    ("path", "polar"),
    [
        ("Diodes / Schottky", True),
        ("Capacitors / Electrolytic", True),
        ("Capacitors / Tantalum", True),
        ("Capacitors / Polarized", True),
        ("LEDs", True),
        ("Capacitors / Non-polarized", False),
        ("Capacitors / Ceramic", False),
        ("Resistors", False),
        ("Fuses", False),
    ],
)
def test_polar_path(path, polar):
    from app.domain.eda.geometry_dedupe import polar_path

    assert polar_path(path) is polar
