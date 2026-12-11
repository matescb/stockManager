"""A category's CAD defaults over REST and MCP (parametric CAD phase 1).

* `PATCH /api/categories/{id}` — `default_symbol_id` (alembic 0092);
* `GET/PUT/DELETE /api/categories/{id}/package-footprints[/{package}]`
  (alembic 0093);
* MCP `get_category_cad`, `set_category_default_symbol`,
  `set_category_package_footprint`, `remove_category_package_footprint`;
* `source=canonical` on the plain symbol / footprint upload.

Refusals, audit rows, workspace isolation (every new endpoint, the
`tests/test_workspace_isolation.py` way) and the two DB triggers.
"""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.domain.audit.models import AuditLog
from app.domain.parts.models import Part
from app.main import app
from tests._factories import create_part, signup_user
from tests.test_eda import _footprint_text, _symbol_text
from tests.test_mcp import _mint, call, call_error, mcp_session


def _category(c: TestClient, name: str, **extra) -> dict:
    r = c.post("/api/categories", json={"name": name, **extra})
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _symbol(c: TestClient, name: str, **form) -> dict:
    r = c.post(
        "/api/eda/symbols",
        files={"file": (f"{name}.kicad_sym", _symbol_text(name).encode(), "text/plain")},
        data=form,
    )
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]


def _distinct_footprint(name: str) -> bytes:
    """`_footprint_text` with a per-name 3D model, so footprints with the
    helper's one pad are not geometry twins of each other (plan item 12
    answers a twin upload with the existing entry)."""
    text = _footprint_text(name).rstrip().removesuffix(")")
    return (text + f'  (model "${{KICAD9_3DMODEL_DIR}}/x.3dshapes/{name}.step")\n)\n').encode()


def _footprint(c: TestClient, name: str, **form) -> dict:
    r = c.post(
        "/api/eda/footprints",
        files={"file": (f"{name}.kicad_mod", _distinct_footprint(name), "text/plain")},
        data=form,
    )
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]


def _put(c: TestClient, category_id: str, package: str, footprint_id: str):
    return c.put(
        f"/api/categories/{category_id}/package-footprints/{package}",
        json={"footprint_id": footprint_id},
    )


def _audit(db, action: str) -> list[AuditLog]:
    return list(
        db.execute(
            select(AuditLog)
            .where(AuditLog.action == action)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        ).scalars()
    )


@pytest.fixture
def readonly_token(authed_client) -> str:
    return _mint(authed_client, read_only=True)["token"]


def _two_workspaces() -> tuple[TestClient, TestClient]:
    a = TestClient(app)
    b = TestClient(app)
    signup_user(a, email=f"a-{uuid.uuid4().hex[:6]}@x.com")
    signup_user(b, email=f"b-{uuid.uuid4().hex[:6]}@x.com")
    return a, b


# ---------------------------------------------------------------------
# default_symbol_id
# ---------------------------------------------------------------------


def test_default_symbol_is_set_read_and_cleared(authed_client, db):
    c = authed_client
    symbol = _symbol(c, "C")
    caps = _category(c, "Capacitors", default_symbol_id=symbol["id"])
    assert caps["default_symbol_id"] == symbol["id"]

    listed = c.get("/api/categories").json()["data"]
    assert [row["default_symbol_id"] for row in listed] == [symbol["id"]]

    cleared = c.patch(f"/api/categories/{caps['id']}", json={"default_symbol_id": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["data"]["default_symbol_id"] is None
    assert _audit(db, "category.updated")[0].comment == "fields=default_symbol_id"


def test_default_symbol_refusals(authed_client):
    c = authed_client
    caps = _category(c, "Capacitors")
    missing = c.patch(
        f"/api/categories/{caps['id']}", json={"default_symbol_id": str(uuid.uuid4())}
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "eda_symbol.not_found"

    symbol = _symbol(c, "C")
    assert c.post(f"/api/eda/symbols/{symbol['id']}/archive").status_code == 200
    archived = c.patch(f"/api/categories/{caps['id']}", json={"default_symbol_id": symbol["id"]})
    assert archived.status_code == 409
    assert archived.json()["code"] == "eda.archived"
    create = c.post("/api/categories", json={"name": "X", "default_symbol_id": symbol["id"]})
    assert create.status_code == 409


def test_an_unchanged_archived_default_symbol_still_saves(authed_client):
    """The settings form round-trips the stored value; refusing an
    unchanged, since-archived one would brick every other edit."""
    c = authed_client
    symbol = _symbol(c, "C")
    caps = _category(c, "Capacitors", default_symbol_id=symbol["id"])
    assert c.post(f"/api/eda/symbols/{symbol['id']}/archive").status_code == 200
    r = c.patch(
        f"/api/categories/{caps['id']}",
        json={"default_symbol_id": symbol["id"], "description": "edited"},
    )
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------
# Package map
# ---------------------------------------------------------------------


def test_put_creates_then_repoints_then_is_idempotent(authed_client, db):
    c = authed_client
    caps = _category(c, "Capacitors")
    first = _footprint(c, "C_0402_1005Metric")
    second = _footprint(c, "C_0402_tuned")

    created = _put(c, caps["id"], "0402 (1005 Metric)", first["id"])
    assert created.status_code == 201, created.text
    body = created.json()["data"]
    assert body["package"] == "0402", "stored normalised"
    assert body["outcome"] == "created"
    assert body["footprint_ref"] == "PCM_SM_uncategorized:C_0402_1005Metric"
    assert body["inherited"] is False

    updated = _put(c, caps["id"], "0402", second["id"])
    assert updated.status_code == 200
    assert updated.json()["data"]["outcome"] == "updated"
    assert updated.json()["data"]["footprint_id"] == second["id"]

    same = _put(c, caps["id"], "0402", second["id"])
    assert same.status_code == 200
    assert same.json()["data"]["outcome"] == "unchanged"

    rows = _audit(db, "category.package_footprint_set")
    assert len(rows) == 2, "an unchanged PUT is not a mutation"
    assert rows[0].target_ids == [uuid.UUID(caps["id"])]
    assert f"footprint_id={second['id']}" in rows[0].comment

    listed = c.get(f"/api/categories/{caps['id']}/package-footprints").json()["data"]
    assert [(e["package"], e["footprint_id"]) for e in listed] == [("0402", second["id"])]


def test_get_lists_own_entries_then_inherited_ones(authed_client):
    c = authed_client
    caps = _category(c, "Capacitors")
    ceramic = _category(c, "Ceramic", parent_id=caps["id"])
    generic = _footprint(c, "C_0402_1005Metric")
    tuned = _footprint(c, "C_0402_tuned")
    c_0603 = _footprint(c, "C_0603_1608Metric")
    _put(c, caps["id"], "0402", generic["id"])
    _put(c, caps["id"], "0603", c_0603["id"])
    _put(c, ceramic["id"], "0402", tuned["id"])

    listed = c.get(f"/api/categories/{ceramic['id']}/package-footprints").json()["data"]
    assert [(e["package"], e["footprint_name"], e["inherited"]) for e in listed] == [
        ("0402", "C_0402_tuned", False),
        ("0603", "C_0603_1608Metric", True),
    ]
    assert listed[1]["category_id"] == caps["id"]


def test_delete_removes_own_entry_and_audits(authed_client, db):
    c = authed_client
    caps = _category(c, "Capacitors")
    fp = _footprint(c, "C_0402_1005Metric")
    _put(c, caps["id"], "0402", fp["id"])

    r = c.delete(f"/api/categories/{caps['id']}/package-footprints/0402")
    assert r.status_code == 200, r.text
    assert c.get(f"/api/categories/{caps['id']}/package-footprints").json()["data"] == []
    assert _audit(db, "category.package_footprint_removed")[0].comment == (
        f"package=0402 footprint_id={fp['id']}"
    )

    again = c.delete(f"/api/categories/{caps['id']}/package-footprints/0402")
    assert again.status_code == 404
    assert again.json()["code"] == "category.package_footprint_not_found"


def test_package_map_refusals(authed_client):
    c = authed_client
    caps = _category(c, "Capacitors")
    fp = _footprint(c, "C_0402_1005Metric")

    listed = _put(c, caps["id"], "DO-214AC, SMA", fp["id"])
    assert listed.status_code == 422
    assert listed.json()["code"] == "category.package_invalid"
    too_long = _put(c, caps["id"], "X" * 41, fp["id"])
    assert too_long.status_code == 422
    # A parenthesised alias would be stored verbatim and never match.
    aliased = _put(c, caps["id"], "SMA (DO-214AC)", fp["id"])
    assert aliased.status_code == 422
    assert aliased.json()["code"] == "category.package_invalid"

    missing = _put(c, caps["id"], "0402", str(uuid.uuid4()))
    assert missing.status_code == 404
    assert missing.json()["code"] == "eda_footprint.not_found"

    unknown_category = _put(c, str(uuid.uuid4()), "0402", fp["id"])
    assert unknown_category.status_code == 404
    assert unknown_category.json()["code"] == "category.not_found"

    extra = c.put(
        f"/api/categories/{caps['id']}/package-footprints/0402",
        json={"footprint_id": fp["id"], "surprise": 1},
    )
    assert extra.status_code == 422

    assert c.post(f"/api/eda/footprints/{fp['id']}/archive").status_code == 200
    archived_fp = _put(c, caps["id"], "0402", fp["id"])
    assert archived_fp.status_code == 409
    assert archived_fp.json()["code"] == "eda.archived"

    live = _footprint(c, "C_0603_1608Metric")
    assert c.post(f"/api/categories/{caps['id']}/archive").status_code == 200
    archived_cat = _put(c, caps["id"], "0603", live["id"])
    assert archived_cat.status_code == 409
    assert archived_cat.json()["code"] == "category.archived"


def test_a_read_only_token_cannot_write_the_map(authed_client):
    c = authed_client
    caps = _category(c, "Capacitors")
    fp = _footprint(c, "C_0402_1005Metric")
    token = _mint(c, read_only=True)["token"]
    ro = TestClient(app)
    ro.headers["Authorization"] = f"Token {token}"
    r = ro.put(
        f"/api/categories/{caps['id']}/package-footprints/0402",
        json={"footprint_id": fp["id"]},
    )
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "auth.token_read_only"


# ---------------------------------------------------------------------
# Workspace isolation — every new endpoint
# ---------------------------------------------------------------------


def test_package_map_endpoints_404_across_workspaces():
    a, b = _two_workspaces()
    caps_a = _category(a, "Capacitors")
    fp_a = _footprint(a, "C_0402_1005Metric")
    assert _put(a, caps_a["id"], "0402", fp_a["id"]).status_code == 201
    caps_b = _category(b, "Capacitors")
    fp_b = _footprint(b, "C_0402_theirs")

    # B cannot read, write or delete on A's category…
    assert b.get(f"/api/categories/{caps_a['id']}/package-footprints").status_code == 404
    assert _put(b, caps_a["id"], "0402", fp_b["id"]).status_code == 404
    assert b.delete(f"/api/categories/{caps_a['id']}/package-footprints/0402").status_code == 404
    # …nor point its own category at A's footprint.
    smuggled = _put(b, caps_b["id"], "0402", fp_a["id"])
    assert smuggled.status_code == 404
    assert smuggled.json()["code"] == "eda_footprint.not_found"

    # A's map is untouched.
    listed = a.get(f"/api/categories/{caps_a['id']}/package-footprints").json()["data"]
    assert [e["footprint_id"] for e in listed] == [fp_a["id"]]


def test_default_symbol_rejects_a_foreign_symbol():
    a, b = _two_workspaces()
    symbol_a = _symbol(a, "C")
    caps_b = _category(b, "Capacitors")
    r = b.patch(f"/api/categories/{caps_b['id']}", json={"default_symbol_id": symbol_a["id"]})
    assert r.status_code == 404
    assert r.json()["code"] == "eda_symbol.not_found"
    created = b.post("/api/categories", json={"name": "X", "default_symbol_id": symbol_a["id"]})
    assert created.status_code == 404


async def test_mcp_category_tools_stay_in_their_workspace():
    a, b = _two_workspaces()
    symbol_a = _symbol(a, "C")
    fp_a = _footprint(a, "C_0402_1005Metric")
    caps_a = _category(a, "Capacitors A")
    _category(b, "Capacitors B")
    async with mcp_session(_mint(b)["token"]) as s:
        assert "category.not_found" in await call_error(
            s, "get_category_cad", category=caps_a["id"]
        )
        assert "eda_symbol.not_found" in await call_error(
            s, "set_category_default_symbol", category="Capacitors B", symbol=symbol_a["id"]
        )
        assert "eda_footprint.not_found" in await call_error(
            s,
            "set_category_package_footprint",
            category="Capacitors B",
            package="0402",
            footprint=fp_a["id"],
        )
        assert "category.not_found" in await call_error(
            s, "remove_category_package_footprint", category=caps_a["id"], package="0402"
        )
        # A's names are not resolvable from B either.
        assert "eda_symbol.not_found" in await call_error(
            s, "set_category_default_symbol", category="Capacitors B", symbol="C"
        )
        assert "eda_footprint.not_found" in await call_error(
            s,
            "set_category_package_footprint",
            category="Capacitors B",
            package="0402",
            footprint="C_0402_1005Metric",
        )


def test_trigger_refuses_a_foreign_default_symbol(db, authed_client):
    caps = _category(authed_client, "Capacitors")
    other = TestClient(app)
    signup_user(other)
    foreign = _symbol(other, "C")
    with pytest.raises(DBAPIError) as caught:
        db.execute(
            text("UPDATE part_categories SET default_symbol_id = :s WHERE id = :c"),
            {"s": foreign["id"], "c": caps["id"]},
        )
    assert "WS001" in str(caught.value) or "not in workspace" in str(caught.value)


def test_trigger_refuses_a_foreign_mapped_footprint(db, authed_client):
    caps = _category(authed_client, "Capacitors")
    other = TestClient(app)
    signup_user(other)
    foreign = _footprint(other, "C_0402_theirs")
    ws_id = db.get(Part, uuid.UUID(create_part(authed_client, "probe"))).workspace_id
    with pytest.raises(DBAPIError) as caught:
        db.execute(
            text(
                "INSERT INTO category_package_footprints (id, workspace_id, "
                "category_id, package, footprint_id, created_at, updated_at) "
                "VALUES (:id, :ws, :c, '0402', :f, now(), now())"
            ),
            {"id": uuid.uuid4(), "ws": ws_id, "c": caps["id"], "f": foreign["id"]},
        )
    assert "WS001" in str(caught.value) or "not in workspace" in str(caught.value)


def test_trigger_refuses_a_foreign_mapped_category(db, authed_client):
    fp = _footprint(authed_client, "C_0402_1005Metric")
    other = TestClient(app)
    signup_user(other)
    foreign = _category(other, "Theirs")
    ws_id = db.get(Part, uuid.UUID(create_part(authed_client, "probe"))).workspace_id
    with pytest.raises(DBAPIError) as caught:
        db.execute(
            text(
                "INSERT INTO category_package_footprints (id, workspace_id, "
                "category_id, package, footprint_id, created_at, updated_at) "
                "VALUES (:id, :ws, :c, '0402', :f, now(), now())"
            ),
            {"id": uuid.uuid4(), "ws": ws_id, "c": foreign["id"], "f": fp["id"]},
        )
    assert "WS001" in str(caught.value) or "not in workspace" in str(caught.value)


# ---------------------------------------------------------------------
# MCP
# ---------------------------------------------------------------------


async def test_mcp_tools_set_read_and_remove(authed_client, db):
    c = authed_client
    library = _category(c, "Canonical", library_slug="canonical")
    symbol = _symbol(c, "C", category_id=library["id"])
    fp = _footprint(c, "C_0402_1005Metric", category_id=library["id"])
    caps = _category(c, "Capacitors")
    ceramic = _category(c, "Ceramic", parent_id=caps["id"])

    async with mcp_session(_mint(c)["token"]) as s:
        view = await call(s, "set_category_default_symbol", category="Capacitors", symbol="C")
        assert view["default_symbol_id"] == symbol["id"]
        assert view["symbol_source"] == "category"
        assert view["symbol_ref_resolved"] == "PCM_SM_canonical:C"

        mapped = await call(
            s,
            "set_category_package_footprint",
            category=caps["id"],
            package="0402 (1005 Metric)",
            footprint=fp["id"],
        )
        assert mapped["outcome"] == "created"
        assert mapped["package"] == "0402"

        child = await call(s, "get_category_cad", category="Ceramic")
        assert child["symbol_inherited_from"] == caps["id"]
        assert child["package_footprints"] == [
            {
                "package": "0402",
                "footprint_id": fp["id"],
                "footprint_name": "C_0402_1005Metric",
                "footprint_ref": "PCM_SM_canonical:C_0402_1005Metric",
                "footprint_archived": False,
                "footprint_source": "manual",
                "category_id": caps["id"],
                "inherited": True,
            }
        ]
        assert "category.package_footprint_not_found" in await call_error(
            s, "remove_category_package_footprint", category=ceramic["id"], package="0402"
        )
        assert "category.package_invalid" in await call_error(
            s,
            "set_category_package_footprint",
            category="Capacitors",
            package="DO-214AC, SMA",
            footprint=fp["id"],
        )
        removed = await call(
            s, "remove_category_package_footprint", category="Capacitors", package="0402"
        )
        assert removed.get("package_footprints") is None
        cleared = await call(s, "set_category_default_symbol", category="Capacitors", symbol=None)
        assert "default_symbol_id" not in cleared

    assert len(_audit(db, "category.package_footprint_set")) == 1
    assert len(_audit(db, "category.package_footprint_removed")) == 1
    assert len(_audit(db, "category.updated")) == 2


async def test_mcp_write_tools_refuse_a_read_only_token(authed_client, readonly_token):
    async with mcp_session(readonly_token) as s:
        text_ = await call_error(
            s, "set_category_package_footprint", category="x", package="0402", footprint="y"
        )
    assert "auth.token_read_only" in text_


# ---------------------------------------------------------------------
# source=canonical
# ---------------------------------------------------------------------


def test_uploads_may_be_labelled_canonical(authed_client, db):
    c = authed_client
    symbol = _symbol(c, "C", source="canonical")
    footprint = _footprint(c, "C_0402_1005Metric", source="canonical")
    plain = _symbol(c, "R")
    assert symbol["source"] == "canonical"
    assert footprint["source"] == "canonical"
    assert plain["source"] == "manual"
    assert _audit(db, "eda_symbol.uploaded")[1].comment.endswith(" source=canonical")

    # Never a vendor name: those are the importer's alone.
    r = c.post(
        "/api/eda/symbols",
        files={"file": ("X.kicad_sym", _symbol_text("X").encode(), "text/plain")},
        data={"source": "snapeda"},
    )
    assert r.status_code == 422

    # Re-uploading the same bytes is the 200 dedupe, unchanged.
    again = c.post(
        "/api/eda/symbols",
        files={"file": ("C.kicad_sym", _symbol_text("C").encode(), "text/plain")},
        data={"source": "canonical"},
    )
    assert again.status_code == 200
    assert again.json()["data"]["id"] == symbol["id"]
