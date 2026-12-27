"""JLCPCB as a secondary provider (edaflow SM-022).

Pins, in this order:

* the request signature, against a vector produced by the owner's working
  JLC client (/mnt/data/WORK/jlc, `jlctool/sign.py`);
* the path allow-list: nothing but component reads can be signed or sent,
  so the same credentials can never reach an order or payment endpoint;
* the answer mapping (assembly stock, library type, price ladder) and the
  ways JLC says no (HTTP 200 with an error code, 401, 429);
* three credentials stored, one for each JLC value;
* linking by C-number through the refresh route, and refresh from the link;
* JLC is never asked by MPN: not by `catalog_lookup`, link-on-create or
  the sweep's link-missing pass;
* `prices`, `provider_stock` and `jlc` on the REST part record and MCP
  `get_part`.
"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.domain.parts.providers import jlcpcb
from app.domain.parts.providers.base import ProviderUpstreamError, make_provider
from app.domain.parts.providers.jlcpcb import (
    JlcpcbProvider,
    normalize_code,
    record_from_component,
    sign_header,
)
from app.main import app
from tests._factories import signup_user

MPN = "CL05B104KO5NNNC"
CODE = "C1525"

_COMPONENT = {
    "componentCode": CODE,
    "componentModel": MPN,
    "componentBrandEn": "Samsung Electro-Mechanics",
    "componentSpecification": "0402",
    "libraryType": "base",
    "preferredComponentFlag": False,
    "stockCount": 31415926,
    "leastNumber": 20,
    "lossNumber": 5,
    "priceRanges": [
        {"startQuantity": 1000, "endQuantity": 9999, "unitPrice": 0.0012},
        {"startQuantity": 20, "endQuantity": 999, "unitPrice": "0.0021"},
    ],
    "datasheetUrl": "https://example.com/c1525.pdf",
}


class _Recorder:
    """Stands in for `_post_jlcpcb`; answers from a queue, records requests."""

    def __init__(self, *answers: httpx.Response) -> None:
        self.answers = list(answers)
        self.requests: list[tuple[str, bytes, dict[str, str]]] = []

    def __call__(self, url: str, content: bytes, headers: dict[str, str]) -> httpx.Response:
        self.requests.append((url, content, headers))
        return self.answers.pop(0)


def _ok(data, *, trace: str = "trace-1") -> httpx.Response:
    return httpx.Response(
        200,
        json={"code": 200, "message": "success", "data": data},
        headers={"J-Trace-ID": trace},
    )


@pytest.fixture
def upstream(monkeypatch):
    def install(*answers: httpx.Response) -> _Recorder:
        recorder = _Recorder(*answers)
        monkeypatch.setattr(jlcpcb, "_post_jlcpcb", recorder)
        return recorder

    return install


def _provider() -> JlcpcbProvider:
    return JlcpcbProvider(
        app_id="app-id-123", access_key="access-key-456", secret_key="secret-key-789"
    )


# ---------------------------------------------------------------------------
# signature + allow-list
# ---------------------------------------------------------------------------
def test_signature_matches_the_owners_working_client():
    """Vector from `jlctool.sign.header` with the same inputs (2026-12-27)."""
    header = sign_header(
        app_id="test-app-id",
        access_key="test-access-key",
        secret_key="test-secret-key",
        method="POST",
        path="/overseas/openapi/component/getComponentDetailByCode",
        body='{"componentCodes":["C1525"]}',
        timestamp=1767000000,
        nonce="abcdefghijklmnopqrstuvwxyz012345",
    )
    assert header == (
        'JOP appid="test-app-id",accesskey="test-access-key",'
        'nonce="abcdefghijklmnopqrstuvwxyz012345",timestamp="1767000000",'
        'signature="rASyg2wWoYHpD4QAa4tuhWQwjaDvPtXIkCKZC+W1Huo="'
    )


def test_a_fresh_nonce_per_request():
    one = sign_header(app_id="a", access_key="b", secret_key="c", method="POST", path="/p", body="")
    two = sign_header(app_id="a", access_key="b", secret_key="c", method="POST", path="/p", body="")
    assert one != two


def test_only_component_reads_are_allow_listed():
    assert jlcpcb._ALLOWED_PATHS == frozenset(
        {
            "/overseas/openapi/component/getComponentDetailByCode",
            "/overseas/openapi/component/getPrivateComponentLibrary",
        }
    )


@pytest.mark.parametrize(
    "path",
    [
        "/overseas/openapi/pcb/order/create",
        "/overseas/openapi/pcb/calculate",
        "/overseas/openapi/jpay/customerJpayAccount/getAccountDetail",
        "/overseas/openapi/component/getComponentDetailByCode/../../pcb/order/create",
    ],
)
def test_any_other_path_is_refused_before_anything_is_signed(path, upstream, monkeypatch):
    recorder = upstream()
    signed: list[str] = []
    monkeypatch.setattr(jlcpcb, "sign_header", lambda **kw: signed.append(kw["path"]) or "x")
    with pytest.raises(ValueError, match="not a component read"):
        _provider()._signed_post(path, {"anything": 1})
    assert signed == []
    assert recorder.requests == []


def test_a_request_carries_the_signature_and_only_the_codes(upstream):
    recorder = upstream(_ok([_COMPONENT]))
    _provider().lookup_codes([CODE])
    ((url, content, headers),) = recorder.requests
    assert url == "https://open.jlcpcb.com/overseas/openapi/component/getComponentDetailByCode"
    assert json.loads(content) == {"componentCodes": [CODE]}
    assert headers["Authorization"].startswith('JOP appid="app-id-123",accesskey="access-key-456",')
    assert "secret-key-789" not in headers["Authorization"]
    assert headers["User-Agent"]


# ---------------------------------------------------------------------------
# lookups
# ---------------------------------------------------------------------------
def test_an_mpn_is_refused_without_a_call(upstream):
    recorder = upstream()
    out = _provider().lookup_mpn(MPN)
    assert out["found"] is False
    assert "C-number" in out["message"]
    # "no match" would be cached as a clean miss and read as "JLC lacks it".
    assert "no match" not in out["message"].lower()
    assert recorder.requests == []


def test_codes_are_normalised():
    assert normalize_code(" c1525 ") == "C1525"
    assert normalize_code("C0") is None
    assert normalize_code("1525") is None
    assert normalize_code("C1525; DROP") is None


def test_lookup_codes_batches_and_reports_misses(upstream, monkeypatch):
    monkeypatch.setattr(jlcpcb, "BATCH_MAX", 2)
    recorder = upstream(_ok([_COMPONENT]), _ok([]))
    out = _provider().lookup_codes(["c1525", "C2", "C1525", "C3", "nonsense"])
    assert [json.loads(r[1])["componentCodes"] for r in recorder.requests] == [
        ["C1525", "C2"],
        ["C3"],
    ]
    assert out["C1525"]["found"] is True
    assert out["C2"] == {"found": False, "result": None, "message": "no match for JLC C-number C2"}
    assert out["C3"]["found"] is False
    assert out["nonsense"]["found"] is False


def test_record_mapping():
    record = record_from_component(_COMPONENT)
    assert record["mpn"] == MPN
    assert record["manufacturer"] == "Samsung Electro-Mechanics"
    assert record["external_id"] == CODE
    assert record["source_url"].endswith("searchTxt=C1525")
    specs = {s["key"]: s["value"] for s in record["specs"]}
    assert specs == {
        "JLC P/N": "C1525",
        "Assembly stock (qty)": "31415926",
        "Library type": "basic",
        "Minimum order (qty)": "20",
        "Attrition (qty)": "5",
        "Unit price (20+)": "0.0021 USD",
        "Unit price (1000+)": "0.0012 USD",
    }
    # Sorted by quantity, and no exponent notation for tiny prices.
    assert [s["key"] for s in record["specs"]][-2:] == ["Unit price (20+)", "Unit price (1000+)"]
    tiny = record_from_component(
        {**_COMPONENT, "priceRanges": [{"startQuantity": 1, "unitPrice": 1e-05}]}
    )
    assert {"key": "Unit price (1+)", "value": "0.00001 USD"} in tiny["specs"]


@pytest.mark.parametrize(
    ("kind", "preferred", "expected"),
    [
        ("base", False, "basic"),
        ("base", True, "basic"),
        ("expand", True, "preferred"),
        ("expand", False, "extended"),
        (None, None, None),
    ],
)
def test_library_type(kind, preferred, expected):
    record = record_from_component(
        {**_COMPONENT, "libraryType": kind, "preferredComponentFlag": preferred}
    )
    assert {s["key"]: s["value"] for s in record["specs"]}.get("Library type") == expected


def test_unreadable_quantities_are_left_out_not_guessed():
    record = record_from_component(
        {
            **_COMPONENT,
            "stockCount": -1,
            "leastNumber": 2.5,
            "lossNumber": "many",
            "priceRanges": "x",
        }
    )
    keys = {s["key"] for s in record["specs"]}
    assert keys == {"JLC P/N", "Library type"}


def test_http_200_with_an_error_code_is_a_failure_with_the_trace_id(upstream):
    upstream(
        httpx.Response(
            200, json={"code": 500, "message": "boom"}, headers={"J-Trace-ID": "abc.123"}
        )
    )
    with pytest.raises(ProviderUpstreamError) as err:
        _provider().lookup_codes([CODE])
    assert "abc.123" in err.value.message
    assert "boom" in err.value.message


def test_a_rejected_key_names_the_three_values_and_hides_them(upstream):
    upstream(httpx.Response(401, json={"code": 401, "message": "bad key secret-key-789"}))
    with pytest.raises(ProviderUpstreamError) as err:
        _provider().lookup_codes([CODE])
    assert "auth failed" in err.value.message
    assert "secret-key-789" not in err.value.message


def test_a_rate_limit_is_a_refusal_for_every_remaining_code(upstream, monkeypatch):
    monkeypatch.setattr(jlcpcb, "BATCH_MAX", 1)
    recorder = upstream(_ok([_COMPONENT]), httpx.Response(429, json={}))
    out = _provider().lookup_codes(["C1525", "C2", "C3"])
    assert out["C1525"]["found"] is True
    assert out["C2"]["message"] == out["C3"]["message"] == "JLCPCB rate limit reached"
    assert len(recorder.requests) == 2  # stopped asking after the refusal


def test_a_timeout_is_an_upstream_failure(monkeypatch):
    def boom(*_a, **_kw):
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(jlcpcb, "_post_jlcpcb", boom)
    with pytest.raises(ProviderUpstreamError, match="unavailable"):
        _provider().lookup_codes([CODE])


def test_make_provider_needs_all_three_values():
    assert make_provider("jlcpcb", "app", "access") is None
    assert make_provider("jlcpcb", "app", None, "secret") is None
    assert isinstance(make_provider("jlcpcb", "app", "access", "secret"), JlcpcbProvider)


# ---------------------------------------------------------------------------
# through the API
# ---------------------------------------------------------------------------
@pytest.fixture
def authed() -> TestClient:
    c = TestClient(app)
    signup_user(c)
    return c


def _configure_jlc(c: TestClient) -> None:
    r = c.put(
        "/api/workspaces/current/provider-credentials",
        json={
            "provider": "jlcpcb",
            "api_key": "app-id-123",
            "api_secret": "access-key-456",
            "api_extra": "secret-key-789",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()["data"]
    assert (body["has_api_key"], body["has_api_secret"], body["has_api_extra"]) == (
        True,
        True,
        True,
    )
    assert "secret-key-789" not in r.text


def _create_part(c: TestClient, mpn: str = MPN) -> str:
    r = c.post("/api/parts", json={"name": "100nF 0402", "part_type": "linked", "mpn": mpn})
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]["id"]


def test_api_extra_is_only_for_jlcpcb(authed):
    r = authed.put(
        "/api/workspaces/current/provider-credentials",
        json={"provider": "mouser", "api_key": "k", "api_extra": "x"},
    )
    assert r.status_code == 422


def test_jlcpcb_cannot_be_the_primary(authed):
    r = authed.patch("/api/workspaces/current", json={"parts_provider": "jlcpcb"})
    assert r.status_code == 422


def test_a_part_created_with_only_jlc_configured_is_not_refused(authed, upstream):
    """Link-on-create asks by MPN, and JLC cannot be: it is not asked at all."""
    recorder = upstream()
    _configure_jlc(authed)
    _create_part(authed)
    assert recorder.requests == []


def test_link_by_c_number_then_refresh_from_the_link(authed, upstream):
    _configure_jlc(authed)
    part_id = _create_part(authed)
    upstream(_ok([_COMPONENT]), _ok([{**_COMPONENT, "stockCount": 7}]))

    r = authed.post(f"/api/parts/{part_id}/refresh-from-provider?provider=jlcpcb&external_id=c1525")
    assert r.status_code == 200, r.text
    body = r.json()["data"]
    assert body["found"] is True
    assert body["link"]["external_id"] == CODE

    fields = {
        row["key"]: row["value"]
        for row in authed.get(f"/api/custom-fields/by-object/part/{part_id}").json()["data"]
    }
    assert fields["jlcpcb:Assembly stock (qty)"] == "31415926"
    assert fields["jlcpcb:Library type"] == "basic"
    assert fields["jlcpcb:Unit price (20+)"] == "0.0021 USD"
    # A secondary never writes the part's own columns.
    part = authed.get(f"/api/parts/{part_id}").json()["data"]
    assert part["manufacturer"] in (None, "")

    r = authed.post(f"/api/parts/{part_id}/refresh-from-provider?provider=jlcpcb")
    assert r.status_code == 200, r.text
    part = authed.get(f"/api/parts/{part_id}").json()["data"]
    assert part["jlc"]["assembly_stock"] == 7
    assert part["jlc"]["code"] == CODE
    assert part["jlc"]["library_type"] == "basic"
    assert part["jlc"]["min_order_qty"] == 20
    assert part["jlc"]["attrition_qty"] == 5
    assert {
        "provider": "jlcpcb",
        "source": "secondary",
        "kind": "assembly",
        "quantity": 7,
    }.items() <= part["provider_stock"][0].items()
    usd = [p for p in part["prices"] if p["provider"] == "jlcpcb"]
    assert usd and usd[0]["currency"] == "USD"
    assert usd[0]["breaks"] == [
        {"min_qty": 20, "unit_price": 0.0021},
        {"min_qty": 1000, "unit_price": 0.0012},
    ]
    # The workspace's own stock is untouched.
    assert part["on_hand"] == 0


def test_no_c_number_is_400_and_calls_nothing(authed, upstream):
    recorder = upstream()
    _configure_jlc(authed)
    part_id = _create_part(authed)
    r = authed.post(f"/api/parts/{part_id}/refresh-from-provider?provider=jlcpcb")
    assert r.status_code == 400
    assert r.json()["code"] == "part.provider_missing_code"
    assert recorder.requests == []


def test_a_bad_c_number_is_422(authed, upstream):
    upstream()
    _configure_jlc(authed)
    part_id = _create_part(authed)
    r = authed.post(f"/api/parts/{part_id}/refresh-from-provider?provider=jlcpcb&external_id=X99")
    assert r.status_code == 422
    assert r.json()["code"] == "part.provider_bad_code"


def test_external_id_is_refused_for_a_provider_searched_by_mpn(authed):
    r = authed.put(
        "/api/workspaces/current/provider-credentials",
        json={"provider": "mouser", "api_key": "k"},
    )
    assert r.status_code == 200
    part_id = _create_part(authed, mpn="NOT-SOLD-ANYWHERE-1")
    r = authed.post(f"/api/parts/{part_id}/refresh-from-provider?provider=mouser&external_id=C1525")
    assert r.status_code == 422
    assert r.json()["code"] == "part.provider_bad_code"


def test_a_part_without_jlc_reads_empty(authed):
    part_id = _create_part(authed)
    part = authed.get(f"/api/parts/{part_id}").json()["data"]
    assert part["provider_stock"] == []
    assert part["jlc"] is None
    listed = authed.get("/api/parts").json()["data"]
    rows = listed["items"] if isinstance(listed, dict) else listed
    assert rows[0]["jlc"] is None


# ---------------------------------------------------------------------------
# never asked by MPN
# ---------------------------------------------------------------------------
def test_the_sweep_never_adds_jlc_by_mpn():
    from app.domain.parts.services.provider_refresh_scope import provider_order

    class _Part:
        linked_provider = None

    order = provider_order(
        _Part(),
        links=[],
        providers_available=["mouser", "jlcpcb"],
        primary=None,
        link_missing_providers=True,
        include_unlinked=True,
    )
    assert [name for name, _ in order] == ["mouser"]


def test_the_sweep_refreshes_a_linked_jlc_part():
    from app.domain.parts.services.provider_refresh_scope import provider_order

    class _Part:
        linked_provider = None

    class _Link:
        provider = "jlcpcb"

    order = provider_order(
        _Part(),
        links=[_Link()],
        providers_available=["jlcpcb"],
        primary=None,
        link_missing_providers=False,
        include_unlinked=False,
    )
    assert order == [("jlcpcb", True)]


def test_catalog_lookup_does_not_ask_jlc(authed, upstream, db):
    from app.domain.parts.services.catalog_lookup import CatalogLookupRefused, configured_clients
    from app.domain.workspaces.models import Workspace

    recorder = upstream()
    _configure_jlc(authed)
    ws_id = authed.get("/api/workspaces/current").json()["data"]["id"]
    ws = db.get(Workspace, ws_id)
    with pytest.raises(CatalogLookupRefused) as err:
        configured_clients(db, ws, "all")
    assert err.value.code == "part.provider_not_configured"
    with pytest.raises(CatalogLookupRefused) as err:
        configured_clients(db, ws, "jlcpcb")
    assert err.value.code == "part.provider_bad_code"
    assert recorder.requests == []


# ---------------------------------------------------------------------------
# MCP get_part
# ---------------------------------------------------------------------------
async def test_mcp_get_part_carries_jlc_prices_and_assembly_stock(authed, upstream):
    from tests.test_mcp import _mint, call, mcp_session

    _configure_jlc(authed)
    part_id = _create_part(authed)
    upstream(_ok([_COMPONENT]))
    r = authed.post(f"/api/parts/{part_id}/refresh-from-provider?provider=jlcpcb&external_id=C1525")
    assert r.status_code == 200, r.text

    async with mcp_session(_mint(authed)["token"]) as s:
        got = await call(s, "get_part", id_or_mpn=part_id)
    assert got["jlc"]["code"] == CODE
    assert got["jlc"]["library_type"] == "basic"
    assert got["provider_stock"][0]["kind"] == "assembly"
    assert got["provider_stock"][0]["quantity"] == 31415926
    assert any(p["provider"] == "jlcpcb" and p["currency"] == "USD" for p in got["prices"])


def test_another_workspaces_jlc_data_is_invisible(authed, upstream):
    """Workspace B links its own part with the same MPN; A sees none of it."""
    other = TestClient(app)
    signup_user(other)
    _configure_jlc(other)
    theirs = _create_part(other)
    upstream(_ok([_COMPONENT]))
    r = other.post(f"/api/parts/{theirs}/refresh-from-provider?provider=jlcpcb&external_id=C1525")
    assert r.status_code == 200, r.text

    mine = _create_part(authed)
    part = authed.get(f"/api/parts/{mine}").json()["data"]
    assert part["jlc"] is None
    assert part["provider_stock"] == []
    assert part["prices"] == []
    # And B's part is not reachable from A at all.
    assert authed.get(f"/api/parts/{theirs}").status_code == 404
