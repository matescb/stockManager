"""Minimal stockManager REST client (standard library only).

Security properties this module keeps:

* The bearer token is sent only in the ``Authorization`` header. It is
  never part of a URL, a log line or an exception message; any error text
  that comes back from the server is scrubbed of it as belt-and-braces.
* Redirects are refused. ``urllib`` copies ``Authorization`` onto a
  redirected request, even to another host, so following one would hand
  the token to whoever the redirect names.
* Plain ``http://`` is refused except to a loopback host (local dev and
  the test suite), so the token never crosses a network in cleartext.
* TLS certificates are verified (``urllib``'s default context).
"""

from __future__ import annotations

import ipaddress
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from typing import Any

DEFAULT_TIMEOUT_S = 30.0
PAGE_LIMIT = 200
_LOOPBACK_NAMES = {"localhost"}


class CliError(Exception):
    """An error the CLI reports to the user and exits non-zero on."""

    exit_code = 1


class ApiError(CliError):
    """The server answered with a non-2xx status."""

    def __init__(self, status: int, message: str, body: Any = None) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.body = body


def _is_loopback(host: str) -> bool:
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalise_base_url(raw: str) -> str:
    """Return the API root (``…/api``) for a configured base URL.

    Accepts ``https://host``, ``https://host/`` and ``https://host/api``.
    """
    url = raw.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise CliError("STOCKMANAGER_URL must be an http(s) URL, e.g. https://parts.example.com")
    if parsed.username or parsed.password:
        raise CliError("STOCKMANAGER_URL must not carry credentials; use STOCKMANAGER_TOKEN")
    if parsed.scheme == "http" and not _is_loopback(parsed.hostname):
        raise CliError("refusing to send the token over plain http to a non-loopback host; use https")
    if not url.endswith("/api"):
        url = url + "/api"
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise CliError(
            f"server answered with a redirect (HTTP {code}); refusing to follow it "
            "with the token attached. Point STOCKMANAGER_URL at the final address."
        )


def _quote(segment: str) -> str:
    return urllib.parse.quote(str(segment), safe="")


class Client:
    """One stockManager workspace, addressed by its bearer token."""

    def __init__(self, base_url: str, token: str, *, timeout: float = DEFAULT_TIMEOUT_S) -> None:
        if not token:
            raise CliError("STOCKMANAGER_TOKEN is not set")
        self._api = normalise_base_url(base_url)
        self._token = token
        self._timeout = timeout
        self._opener = urllib.request.build_opener(_NoRedirect())

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Client:
        env = os.environ if env is None else env
        url = env.get("STOCKMANAGER_URL", "")
        if not url:
            raise CliError("STOCKMANAGER_URL is not set (e.g. https://parts.example.com)")
        return cls(url, env.get("STOCKMANAGER_TOKEN", ""))

    # -- transport ---------------------------------------------------------

    def _scrub(self, text: str) -> str:
        return text.replace(self._token, "<token>") if self._token else text

    def request(self, method: str, path: str, body: Any = None, query: dict | None = None) -> Any:
        """Send one request and return the envelope's ``data``."""
        url = self._api + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = None
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raise self._api_error(exc) from None
        except urllib.error.URLError as exc:
            raise CliError(f"cannot reach {self._api}: {self._scrub(str(exc.reason))}") from None
        except TimeoutError:
            raise CliError(f"timed out after {self._timeout:.0f}s talking to {self._api}") from None
        if not raw:
            return None
        try:
            envelope = json.loads(raw)
        except ValueError:
            raise CliError(f"{method} {path}: server did not answer JSON") from None
        if not isinstance(envelope, dict) or "data" not in envelope:
            raise CliError(f"{method} {path}: answer is not a {{data, status}} envelope")
        return envelope["data"]

    def _api_error(self, exc: urllib.error.HTTPError) -> ApiError:
        body: Any = None
        message = exc.reason or "error"
        try:
            body = json.loads(exc.read() or b"null")
        except ValueError:
            body = None
        if isinstance(body, dict):
            status = body.get("status")
            if isinstance(status, dict) and status.get("message"):
                message = status["message"]
            elif body.get("detail"):
                message = body["detail"]
        return ApiError(exc.code, self._scrub(str(message)), body)

    # -- contract ----------------------------------------------------------

    def recipients(self) -> list[dict]:
        return self.request("GET", "/secret-recipients") or []

    def unit(self, code: str) -> dict:
        return self.request("GET", f"/units/by-code/{_quote(code)}")

    def secrets(self, code: str) -> list[dict]:
        return self.request("GET", f"/units/by-code/{_quote(code)}/secrets") or []

    def ciphertext(self, code: str, secret_id: str) -> str:
        data = self.request(
            "GET", f"/units/by-code/{_quote(code)}/secrets/{_quote(secret_id)}/ciphertext"
        )
        if not isinstance(data, dict) or not isinstance(data.get("ciphertext"), str):
            raise CliError("ciphertext answer has no 'ciphertext' string")
        return data["ciphertext"]

    def put_secret(
        self, code: str, *, kind: str, label: str | None, ciphertext: str, recipient_ids: list[str]
    ) -> dict:
        body = {"kind": kind, "label": label, "ciphertext": ciphertext, "recipient_ids": recipient_ids}
        return self.request("POST", f"/units/by-code/{_quote(code)}/secrets", body)

    def post_event(self, code: str, event: dict) -> dict:
        return self.request("POST", f"/units/by-code/{_quote(code)}/events", event)

    def iter_units(self) -> Iterator[dict]:
        """Walk ``GET /api/units`` page by page.

        Accepts both a bare list and the ``{items, next_cursor}`` page shape
        the parts list uses (docs/api/README.md, "Pagination").
        """
        cursor: str | None = None
        while True:
            data = self.request("GET", "/units", query={"limit": PAGE_LIMIT, "cursor": cursor})
            if isinstance(data, list):
                yield from data
                return
            yield from (data or {}).get("items") or []
            cursor = (data or {}).get("next_cursor")
            if not cursor:
                return
