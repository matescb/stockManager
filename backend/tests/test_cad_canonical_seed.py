"""`scripts/cad_canonical_seed.py` — the owner-run canonical library seed.

The script talks HTTP; here its transport is a `TestClient`, so the run
exercises the real upload, category and package-map routes in-process.
The KiCad files are tiny stand-ins written to `tmp_path` — no KiCad
content is needed (or committed) to test the flow. The real entry list
is loaded and checked for the rules it must keep.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from tests._factories import create_part
from tests.test_eda import _footprint_text, _symbol_text

_REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "cad_canonical_seed", _REPO / "scripts" / "cad_canonical_seed.py"
)
seed = importlib.util.module_from_spec(_spec)
# Registered before exec: `dataclasses` resolves a class's module through
# `sys.modules`.
sys.modules[_spec.name] = seed
_spec.loader.exec_module(seed)


_ENTRIES = """
kicad_version = "test"

[classes]
capacitor = "caps"
resistor = "resistors"

[[symbol]]
library = "Device"
name = "C"
classes = ["capacitor"]

[[symbol]]
library = "Device"
name = "R"
classes = ["resistor"]

[[symbol_series]]
library = "Connector_Generic"
pattern = "Conn_01x{n:02d}"
from = 1
to = 2

[[footprint]]
library = "Capacitor_SMD"
name = "C_0402_1005Metric"
classes = ["capacitor"]
packages = ["0402"]

[[footprint]]
library = "Capacitor_SMD"
name = "C_0603_1608Metric"
classes = ["capacitor"]
packages = ["0603"]

[[footprint]]
library = "Resistor_SMD"
name = "R_0402_1005Metric"
classes = ["resistor"]
packages = ["0402"]
"""


def _distinct_footprint(name: str) -> str:
    """A footprint whose pads differ per entry, as real KiCad 0402 and 0603
    land patterns do: the upload's geometry-twin check would otherwise
    answer `C_0603` with the identical-pad `C_0402` row."""
    pad = 0.5 + 0.1 * (sum(name.encode()) % 50)
    return _footprint_text(name).replace(
        "(size 1 1)", f"(size {pad:.1f} {pad:.1f})", 1
    )


def _libs(root: Path, entry_list) -> Path:
    for entry in entry_list.entries:
        path = entry.path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        text = _symbol_text(entry.name) if entry.kind == "symbol" else _distinct_footprint(entry.name)
        path.write_text(text)
    return root


def _api(client) -> seed.Api:
    def send(method, path, body, form, file):
        if file is not None:
            r = client.request(
                method,
                path,
                data=form,
                files={"file": (file[0], file[1], "application/octet-stream")},
            )
        else:
            r = client.request(method, path, json=body)
        return seed.Response(r.status_code, r.json(), dict(r.headers))

    return seed.Api(send, pace=False, log=lambda *_: None)


@pytest.fixture
def entry_list(tmp_path):
    path = tmp_path / "entries.toml"
    path.write_text(_ENTRIES)
    return seed.load_entries(path)


def _categories(client) -> tuple[dict, dict]:
    caps = client.post("/api/categories", json={"name": "Capacitors"}).json()["data"]
    ceramic = client.post(
        "/api/categories", json={"name": "Ceramic", "parent_id": caps["id"]}
    ).json()["data"]
    resistors = client.post("/api/categories", json={"name": "Resistors"}).json()["data"]
    return ceramic, resistors


_WIRING = {"Capacitors / Ceramic": "capacitor", "Resistors": "resistor"}


def test_dry_run_changes_nothing(authed_client, entry_list, tmp_path):
    libs = _libs(tmp_path / "libs", entry_list)
    _categories(authed_client)
    report = seed.run(
        entry_list, libs=libs, api=_api(authed_client), apply=False, wiring=_WIRING
    )
    assert report.errors == []
    assert report.counts["would upload"] == 7
    assert report.counts["would set symbol"] == 2
    assert report.counts["would map"] == 3
    assert authed_client.get("/api/eda/symbols").json()["data"] == []
    assert authed_client.get("/api/eda/footprints").json()["data"] == []


def test_apply_uploads_wires_and_a_rerun_changes_nothing(authed_client, entry_list, tmp_path):
    c = authed_client
    libs = _libs(tmp_path / "libs", entry_list)
    ceramic, resistors = _categories(c)
    api = _api(c)

    first = seed.run(entry_list, libs=libs, api=api, apply=True, wiring=_WIRING)
    assert first.errors == []
    assert first.counts["uploaded"] == 7
    assert first.counts["set symbol"] == 2
    assert first.counts["mapped"] == 3

    symbols = {row["name"]: row for row in c.get("/api/eda/symbols").json()["data"]}
    assert {row["source"] for row in symbols.values()} == {"canonical"}
    cats = {row["id"]: row for row in c.get("/api/categories").json()["data"]}
    assert cats[ceramic["id"]]["default_symbol_id"] == symbols["C"]["id"]
    assert cats[resistors["id"]]["default_symbol_id"] == symbols["R"]["id"]

    # The owner rule, end to end: C and R 0402 are different footprints.
    cap_map = c.get(f"/api/categories/{ceramic['id']}/package-footprints").json()["data"]
    res_map = c.get(f"/api/categories/{resistors['id']}/package-footprints").json()["data"]
    assert {e["package"]: e["footprint_name"] for e in cap_map} == {
        "0402": "C_0402_1005Metric",
        "0603": "C_0603_1608Metric",
    }
    assert {e["package"]: e["footprint_name"] for e in res_map} == {"0402": "R_0402_1005Metric"}

    audit_before = len(c.get("/api/audit").json()["data"])
    second = seed.run(entry_list, libs=libs, api=api, apply=True, wiring=_WIRING)
    assert second.errors == []
    assert set(second.counts) == {"exists", "symbol ok", "map ok"}
    assert second.counts["exists"] == 7
    assert len(c.get("/api/audit").json()["data"]) == audit_before, "re-run wrote nothing"


def test_a_name_held_by_a_vendor_entry_is_left_alone(authed_client, entry_list, tmp_path):
    c = authed_client
    libs = _libs(tmp_path / "libs", entry_list)
    _categories(c)
    hand = c.post(
        "/api/eda/footprints",
        files={"file": ("x.kicad_mod", _footprint_text("C_0402_1005Metric", "mine").encode())},
    )
    assert hand.status_code == 201

    report = seed.run(entry_list, libs=libs, api=_api(c), apply=True, wiring=_WIRING)
    assert report.counts["name taken"] == 1
    assert report.counts["skipped"] == 1, "the 0402 mapping is not wired to someone's own file"
    ceramic = next(
        row for row in c.get("/api/categories").json()["data"] if row["name"] == "Ceramic"
    )
    mapped = c.get(f"/api/categories/{ceramic['id']}/package-footprints").json()["data"]
    assert [e["package"] for e in mapped] == ["0603"]


def test_a_dedupe_onto_a_vendor_row_is_not_wired(authed_client, entry_list, tmp_path):
    """Same name AND bytes as a hand upload: the server answers 200 with
    that row. The seed must still treat it as somebody else's."""
    c = authed_client
    libs = _libs(tmp_path / "libs", entry_list)
    _categories(c)
    hand = c.post(
        "/api/eda/footprints",
        files={"file": ("x.kicad_mod", _distinct_footprint("C_0402_1005Metric").encode())},
    )
    assert hand.status_code == 201
    api = _api(c)
    api.list_entries = lambda kind: []  # as if the listing had not shown it

    report = seed.run(entry_list, libs=libs, api=api, apply=True, wiring=_WIRING)
    assert report.counts["name taken"] == 1
    assert report.counts["skipped"] == 1


def test_a_twin_answered_under_another_name_is_not_wired(authed_client, entry_list, tmp_path):
    """The server's geometry-twin check answers an upload with ANOTHER
    entry (`found_existing`). Recording that id under the uploaded name
    would wire, say, every electrolytic to the plain `C` symbol."""
    c = authed_client
    libs = _libs(tmp_path / "libs", entry_list)
    _categories(c)
    api = _api(c)
    real_upload = api.upload
    answered: dict[str, seed.Response] = {}

    def upload(entry, content, category_id):
        if entry.kind == "symbol" and entry.name == "R" and "C" in answered:
            twin = answered["C"]
            return seed.Response(200, {"data": {**twin.body["data"], "found_existing": True}}, {})
        resp = real_upload(entry, content, category_id)
        answered[entry.name] = resp
        return resp

    api.upload = upload
    report = seed.run(entry_list, libs=libs, api=api, apply=True, wiring=_WIRING)
    assert report.counts["twin of another entry"] == 1
    resistors = next(
        row for row in c.get("/api/categories").json()["data"] if row["name"] == "Resistors"
    )
    assert resistors["default_symbol_id"] is None, "R's class is not wired to C"


def test_seeded_capacitors_resolve_in_kicad(authed_client, entry_list, tmp_path):
    """Seed -> a part with only a package spec is placeable with the
    canonical symbol and the mapped footprint."""
    c = authed_client
    libs = _libs(tmp_path / "libs", entry_list)
    ceramic, _ = _categories(c)
    seed.run(entry_list, libs=libs, api=_api(c), apply=True, wiring=_WIRING)
    part_id = create_part(c, "C 100 nF 0402", category_id=ceramic["id"])
    c.post(
        "/api/custom-fields",
        json={"object_type": "part", "object_id": part_id, "key": "package",
              "value": "0402 (1005 Metric)"},
    )
    c.put(f"/api/parts/{part_id}/eda", json={"value": "100n"})
    eda = c.get(f"/api/parts/{part_id}/eda").json()["data"]
    assert eda["symbol_source"] == "category"
    assert eda["footprint_source"] == "package_map"
    assert eda["footprint_ref_resolved"] == "PCM_SM_uncategorized:C_0402_1005Metric"


def test_missing_local_files_stop_an_apply(authed_client, entry_list, tmp_path):
    report = seed.run(entry_list, libs=tmp_path / "empty", api=_api(authed_client), apply=True)
    assert len(report.errors) == 7
    assert authed_client.get("/api/eda/symbols").json()["data"] == []


def test_unknown_wiring_class_is_refused(entry_list, tmp_path):
    path = tmp_path / "wiring.toml"
    path.write_text('[categories]\n"Resistors" = "unobtainium"\n')
    with pytest.raises(seed.SeedError):
        seed.load_wiring(path, entry_list)


def test_the_entry_list_in_the_repo_is_valid():
    """The committed list loads, keeps one symbol per class, and keeps
    each class's footprints its own — no C_ footprint serves resistors."""
    entry_list = seed.load_entries(seed.DEFAULT_ENTRIES)
    assert entry_list.kicad_version == "10.0.6"
    assert entry_list.symbol_for("capacitor").name == "C"
    assert entry_list.symbol_for("capacitor_tantalum").name == "C_Polarized"
    prefixes = {"resistor": "R_", "capacitor": "C_", "led": "LED_", "fuse": "Fuse_"}
    for cls, prefix in prefixes.items():
        names = [fp.name for fp in entry_list.footprints_for(cls)]
        assert names and all(name.startswith(prefix) for name in names), cls
    r0402 = [fp for fp in entry_list.footprints_for("resistor") if "0402" in fp.packages]
    c0402 = [fp for fp in entry_list.footprints_for("capacitor") if "0402" in fp.packages]
    assert r0402[0].name != c0402[0].name
    connectors = [e.name for e in entry_list.entries if e.name.startswith("Conn_01x")]
    assert len(connectors) == 40


def test_entry_list_validation_catches_mistakes(tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text(
        '[classes]\nc = "x"\n'
        '[[symbol]]\nlibrary = "Device"\nname = "C"\nclasses = ["c"]\n'
        '[[symbol]]\nlibrary = "Device"\nname = "C2"\nclasses = ["c", "nope"]\n'
    )
    with pytest.raises(seed.SeedError) as caught:
        seed.load_entries(path)
    assert "more than one symbol" in str(caught.value)
    assert "unknown class" in str(caught.value)
