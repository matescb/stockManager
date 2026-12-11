"""REST client: envelope, auth header, redirects, URL policy, pagination."""

from __future__ import annotations

import pytest
from conftest import TOKEN, FakeServer, two_recipients

from sm_unit.api import ApiError, CliError, Client, normalise_base_url


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("https://parts.example.com", "https://parts.example.com/api"),
        ("https://parts.example.com/", "https://parts.example.com/api"),
        ("https://parts.example.com/api/", "https://parts.example.com/api"),
        ("http://127.0.0.1:8000", "http://127.0.0.1:8000/api"),
        ("http://localhost:8000/api", "http://localhost:8000/api"),
    ],
)
def test_normalise_base_url_accepts_host_or_api_root(raw, want):
    assert normalise_base_url(raw) == want


@pytest.mark.parametrize(
    "raw",
    [
        "http://parts.example.com",  # token in cleartext over a network
        "https://user:pw@parts.example.com",
        "ftp://parts.example.com",
        "parts.example.com",
    ],
)
def test_normalise_base_url_refuses_unsafe_or_malformed(raw):
    with pytest.raises(CliError):
        normalise_base_url(raw)


def test_missing_env_is_a_clear_error():
    with pytest.raises(CliError, match="STOCKMANAGER_URL"):
        Client.from_env({})
    with pytest.raises(CliError, match="STOCKMANAGER_TOKEN"):
        Client.from_env({"STOCKMANAGER_URL": "https://x.example.com"})


def test_token_travels_only_in_the_authorization_header(server):
    server.state.recipients = two_recipients()
    assert server.client().recipients() == two_recipients()
    req = server.state.requests[-1]
    assert req.headers["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in req.path
    assert all(TOKEN not in str(v) for v in req.query.values())


def test_error_envelope_message_is_surfaced_and_token_scrubbed(server):
    server.state.error = (422, {"data": None,
                                "status": {"category": "invalid", "message": f"nope {TOKEN}"}})
    with pytest.raises(ApiError) as info:
        server.client().recipients()
    assert info.value.status == 422
    assert "nope" in str(info.value)
    assert TOKEN not in str(info.value)


def test_redirect_is_refused_and_target_never_sees_the_token(server):
    other = FakeServer()
    try:
        server.state.redirect_to = other.url
        with pytest.raises(CliError, match="redirect"):
            server.client().recipients()
        assert other.state.requests == []
    finally:
        other.close()


def test_codes_are_path_quoted(server):
    server.state.units["A/B 1"] = {"code": "A/B 1"}
    assert server.client().unit("A/B 1") == {"code": "A/B 1"}
    assert server.state.requests[-1].path == "/api/units/by-code/A%2FB%201"


def test_iter_units_follows_next_cursor(server):
    server.state.unit_page_size = 2
    for code in ("U1", "U2", "U3", "U4", "U5"):
        server.state.units[code] = {"code": code}
    assert [u["code"] for u in server.client().iter_units()] == ["U1", "U2", "U3", "U4", "U5"]
    assert len([r for r in server.state.requests if r.path == "/api/units"]) == 3


def test_unreachable_server_is_a_cli_error():
    c = Client("http://127.0.0.1:9", TOKEN, timeout=2)
    with pytest.raises(CliError, match="cannot reach") as info:
        c.recipients()
    assert TOKEN not in str(info.value)
