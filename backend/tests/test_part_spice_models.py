"""Several SPICE models per part, with origin and conditions (SM-020 part 2).

`part_eda.spice_datafile_id` stays the default; `part_spice_models` adds
more and describes each. Read on `GET /api/parts/{id}/eda` → `spice_models`
and MCP `get_part_eda`; written by `PUT/DELETE
/api/parts/{id}/spice-models/{datafile_id}` and MCP `attach_spice_model` /
`detach_spice_model`.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from tests._factories import create_part, signup_user
from tests.test_eda import STEP_BYTES
from tests.test_eda_spice_binding_rest import _upload_spice
from tests.test_mcp import _mint, call, call_error, mcp_session

_CAP = b".subckt GRM 1 2\nC1 1 2 1u\n.ends\n"


def _cap_model(c: TestClient, bias: int) -> dict:
    body = _CAP.replace(b"1u", f"{bias}n".encode())
    return _upload_spice(c, f"GRM155C81A105KA12D_DC{bias}V_25degC", body)


def _models(c: TestClient, part_id: str) -> list[dict]:
    r = c.get(f"/api/parts/{part_id}/eda")
    assert r.status_code == 200, r.text
    return r.json()["data"]["spice_models"]


def test_default_plus_two_bias_models_with_conditions(authed_client):
    c = authed_client
    pid = create_part(c, "Cap", mpn="SPM-CAP-1")
    vendor, dc0, dc5 = (_upload_spice(c, "vendor_cap", _CAP), _cap_model(c, 0), _cap_model(c, 5))
    r = c.put(f"/api/parts/{pid}/eda", json={"spice_datafile_id": vendor["id"]})
    assert r.status_code == 200, r.text

    for model, bias in ((dc5, 5), (dc0, 0)):
        r = c.put(
            f"/api/parts/{pid}/spice-models/{model['id']}",
            json={"origin": "murata_mirror", "dc_v": bias, "temp_c": 25},
        )
        assert r.status_code == 200, r.text
    # Labelling the existing default model is the same call.
    r = c.put(f"/api/parts/{pid}/spice-models/{vendor['id']}", json={"origin": "vendor"})
    assert r.status_code == 200, r.text

    models = _models(c, pid)
    assert [m["datafile_id"] for m in models] == [vendor["id"], dc0["id"], dc5["id"]]
    assert models[0]["is_default"] is True and models[0]["origin"] == "vendor"
    assert models[1]["conditions"] == {"dc_v": 0.0, "temp_c": 25.0}
    assert models[2]["conditions"] == {"dc_v": 5.0, "temp_c": 25.0}
    assert models[2]["origin"] == "murata_mirror" and models[2]["is_default"] is False
    f = c.get(models[2]["file_url"])
    assert f.status_code == 200 and b".subckt GRM" in f.content
    # The default is still the binding's file: nothing about it changed.
    assert c.get(f"/api/parts/{pid}/eda").json()["data"]["spice_datafile_id"] == vendor["id"]


def test_a_default_without_a_row_is_listed_with_null_origin(authed_client):
    c = authed_client
    pid = create_part(c, "Op amp", mpn="SPM-OPA-1")
    model = _upload_spice(c, "opa", _CAP)
    c.put(f"/api/parts/{pid}/eda", json={"spice_datafile_id": model["id"]})
    [only] = _models(c, pid)
    assert only["is_default"] and only["origin"] is None
    assert only["conditions"] == {"dc_v": None, "temp_c": None}


def test_attach_to_a_part_without_eda_and_detach(authed_client):
    c = authed_client
    pid = create_part(c, "Bare", mpn="SPM-BARE-1")
    assert c.get(f"/api/parts/{pid}/eda").json()["data"] is None
    model = _cap_model(c, 3)
    r = c.put(f"/api/parts/{pid}/spice-models/{model['id']}", json={"origin": "user"})
    assert r.status_code == 200, r.text
    [m] = _models(c, pid)
    assert m["is_default"] is False and m["origin"] == "user"

    r = c.delete(f"/api/parts/{pid}/spice-models/{model['id']}")
    assert r.status_code == 200 and r.json()["data"]["spice_models"] == []
    r = c.delete(f"/api/parts/{pid}/spice-models/{model['id']}")
    assert r.status_code == 404 and r.json()["code"] == "eda.spice_model_not_attached"


def test_refusals(authed_client):
    c = authed_client
    pid = create_part(c, "R", mpn="SPM-R-1")
    step = c.post(
        "/api/eda/datafiles",
        files={"file": ("body.step", STEP_BYTES, "application/octet-stream")},
    ).json()["data"]
    r = c.put(f"/api/parts/{pid}/spice-models/{step['id']}", json={})
    assert r.status_code == 422 and r.json()["code"] == "eda.unsupported_kind"

    model = _cap_model(c, 1)
    r = c.put(f"/api/parts/{pid}/spice-models/{model['id']}", json={"origin": "internet"})
    assert r.status_code == 422

    other = TestClient(app)
    signup_user(other, email="spm-other@x.com")
    foreign = _upload_spice(other, "foreign", _CAP)
    r = c.put(f"/api/parts/{pid}/spice-models/{foreign['id']}", json={})
    assert r.status_code == 404, "another workspace's file reads as not found"


async def test_mcp_attach_and_get_part_eda(authed_client):
    c = authed_client
    pid = create_part(c, "Cap", mpn="SPM-MCP-1")
    model = _cap_model(c, 5)
    token = _mint(c)["token"]
    async with mcp_session(token) as s:
        out = await call(
            s, "attach_spice_model", part_id_or_mpn="SPM-MCP-1", datafile_id=model["id"],
            origin="murata_mirror", dc_v=5, temp_c=25, note="Murata SimSurfing",
        )
        assert out["created"] is True
        eda = await call(s, "get_part_eda", part_id="SPM-MCP-1")
        err = await call_error(
            s, "detach_spice_model", part_id_or_mpn="SPM-MCP-1",
            datafile_id="00000000-0000-0000-0000-000000000000",
        )
    [m] = eda["spice_models"]
    assert m["origin"] == "murata_mirror" and m["note"] == "Murata SimSurfing"
    assert m["conditions"] == {"dc_v": 5.0, "temp_c": 25.0}
    assert "eda.spice_model_not_attached" in err
    assert _models(c, pid) == eda["spice_models"]
