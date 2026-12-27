"""JLCPCB open API — live assembly stock and price by C-number.

JLC is a SECONDARY provider of a peculiar kind: it cannot be asked by MPN.
Its component API answers only for JLC's own catalogue numbers (`C1525`),
so a part is linked to JLC by storing its C-number on the part's
`part_provider_links` row, and every refresh starts from that link
(`provider_fields.CODE_KEYED_PROVIDER_NAMES`). Finding the C-number for an
MPN is a separate, operator-run matching job; nothing here guesses one.

What JLC reports is ASSEMBLY stock — what JLC's own assembly service holds
— not LCSC's shelf stock, and never the owner's own. It is stored under
its own key, `Assembly stock (qty)`, so nothing can read it as either.

**Only the component paths can be reached.** The same credentials can
create and pay for PCB orders (`/overseas/openapi/pcb/…`). `_ALLOWED_PATHS`
is the whole list; `_signed_post` refuses any other path BEFORE it signs,
so no caller, argument or future edit to a call site can reach an order
or payment endpoint without first editing that set, which
`tests/test_jlcpcb_provider.py` pins.

Signature (JLC "API request signature", checked against the owner's
working client in /mnt/data/WORK/jlc): one header,
`Authorization: JOP appid="…",accesskey="…",nonce="…",timestamp="…",signature="…"`
with signature = Base64(HMAC-SHA256(secret_key,
"POST\\n<path>\\n<unix seconds>\\n<32-char nonce>\\n<raw body>\\n")).
HTTP 200 is not success: the body's `code` must be 200 as well. JLC
support asks for the `J-Trace-ID` response header, so every error carries
it.

Each attempt is signed afresh, so this module does NOT use the shared
retrying transport (`make_retrying_client`): replaying a request replays
its nonce. A failed call is one failure for the circuit breaker
(`provider_cache`), and the next refresh tries again.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import string
import time
from collections.abc import Iterable, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.domain.parts.providers.base import MpnLookupResult, ProviderUpstreamError
from app.domain.parts.services.provider_quota import QUOTA, account_key

__all__ = [
    "BATCH_MAX",
    "JlcpcbProvider",
    "MPN_SEARCH_REFUSAL",
    "normalize_code",
    "sign_header",
]

NAME = "jlcpcb"
_ENDPOINT = "https://open.jlcpcb.com"
_DETAIL_PATH = "/overseas/openapi/component/getComponentDetailByCode"
_PRIVATE_LIBRARY_PATH = "/overseas/openapi/component/getPrivateComponentLibrary"
#: Every path this module may sign. Component reads only — never `/pcb/`,
#: never anything that orders or pays.
_ALLOWED_PATHS: frozenset[str] = frozenset({_DETAIL_PATH, _PRIVATE_LIBRARY_PATH})

_TIMEOUT_SEC = 10.0
#: Codes per call. JLC is said to take up to 1000; its rate limits are
#: undocumented, so start well below.
BATCH_MAX = 100
_CODE_RE = re.compile(r"C[1-9][0-9]{0,11}")
_NONCE_ALPHABET = string.ascii_letters + string.digits
_USER_AGENT = "stockmanager-jlcpcb/1.0"
_RATE_LIMIT_MESSAGE = "JLCPCB rate limit reached"

class _RateLimited(Exception):
    """JLC said slow down. Reported as a refusal, never as a miss."""


MPN_SEARCH_REFUSAL = (
    "JLCPCB cannot be searched by MPN; set the part's JLC C-number "
    "(e.g. C1525) to link it"
)

#: JLC's own words -> ours. `expand` is JLC's "extended" library; an
#: extended part with `preferredComponentFlag` is a "preferred extended"
#: part (no feeder-loading fee), reported as `preferred`.
_LIBRARY_BASIC = "base"


def normalize_code(value: str | None) -> str | None:
    """`" c1525 "` -> `"C1525"`; None for anything that is not a C-number."""
    text = (value or "").strip().upper()
    return text if _CODE_RE.fullmatch(text) else None


def sign_header(
    *,
    app_id: str,
    access_key: str,
    secret_key: str,
    method: str,
    path: str,
    body: str,
    timestamp: int | None = None,
    nonce: str | None = None,
) -> str:
    """The `Authorization` header value for one request."""
    timestamp = int(time.time()) if timestamp is None else timestamp
    nonce = nonce or "".join(secrets.choice(_NONCE_ALPHABET) for _ in range(32))
    text = f"{method}\n{path}\n{timestamp}\n{nonce}\n{body}\n"
    digest = hmac.new(secret_key.encode(), text.encode(), hashlib.sha256).digest()
    signature = base64.b64encode(digest).decode()
    return (
        f'JOP appid="{app_id}",accesskey="{access_key}",nonce="{nonce}",'
        f'timestamp="{timestamp}",signature="{signature}"'
    )


def _post_jlcpcb(url: str, content: bytes, headers: dict[str, str]) -> httpx.Response:
    """Network seam — tests monkeypatch this single function.

    A plain client, not the shared retrying one (module docstring), and
    no redirects: a signed request goes to JLC or nowhere.
    """
    with httpx.Client(timeout=_TIMEOUT_SEC, follow_redirects=False) as client:
        return client.post(url, content=content, headers=headers)


class JlcpcbProvider:
    name = NAME

    def __init__(self, app_id: str, access_key: str, secret_key: str) -> None:
        # `api_key` is what `provider_quota.provider_account` reads to name
        # the allowance this client spends; the App ID is that account.
        self.api_key = app_id
        self._app_id = app_id
        self._access_key = access_key
        self._secret_key = secret_key

    # -- the PartsProvider protocol ------------------------------------
    def lookup_mpn(self, mpn: str) -> MpnLookupResult:
        """Look up ONE C-number. Anything else is refused without a call.

        Named for the protocol every provider shares; JLC has no MPN
        search, so the "MPN" here must be a C-number (the part's link
        supplies it). The refusal message deliberately avoids "no match",
        which `provider_cache` would cache as a clean miss.
        """
        code = normalize_code(mpn)
        if code is None:
            return {"found": False, "result": None, "message": MPN_SEARCH_REFUSAL}
        return self.lookup_codes([code])[code]

    # -- batches -------------------------------------------------------
    def lookup_codes(self, codes: Iterable[str]) -> dict[str, MpnLookupResult]:
        """One answer per distinct valid C-number, in batches of `BATCH_MAX`.

        A code JLC does not return is a clean miss ("no match for …"). An
        invalid code is answered without a call. Raises
        `ProviderUpstreamError` when JLC cannot be asked at all.
        """
        wanted: list[str] = []
        out: dict[str, MpnLookupResult] = {}
        for raw in codes:
            code = normalize_code(raw)
            if code is None:
                out[str(raw)] = {
                    "found": False,
                    "result": None,
                    "message": f"not a JLC C-number: {str(raw)[:40]!r}",
                }
            elif code not in wanted:
                wanted.append(code)
        for start in range(0, len(wanted), BATCH_MAX):
            batch = wanted[start : start + BATCH_MAX]
            try:
                self._fetch(batch, out)
            except _RateLimited:
                # This batch and every later one: asking again now would
                # only be refused again. The sweep reads the message as
                # quota and stops (`provider_refresh_job.looks_like_quota`).
                for code in wanted[start:]:
                    out[code] = {"found": False, "result": None, "message": _RATE_LIMIT_MESSAGE}
                break
        return out

    def _fetch(self, batch: Sequence[str], out: dict[str, MpnLookupResult]) -> None:
        """Fill `out` with one answer per code in `batch`."""
        QUOTA.note_call(NAME, account_key(self._app_id))
        data = self._signed_post(_DETAIL_PATH, {"componentCodes": list(batch)})
        if data is None:
            data = []
        if not isinstance(data, list):
            raise ProviderUpstreamError(
                NAME, "JLCPCB answered with something other than a component list"
            )
        by_code = {}
        for item in data:
            if isinstance(item, dict):
                code = normalize_code(item.get("componentCode"))
                if code is not None:
                    by_code[code] = item
        for code in batch:
            item = by_code.get(code)
            if item is None:
                message = f"no match for JLC C-number {code}"
                out[code] = {"found": False, "result": None, "message": message}
                continue
            out[code] = {
                "found": True,
                "result": record_from_component(item),
                "match": "exact",
                "message": None,
            }
        return None

    # -- the one way out -----------------------------------------------
    def _signed_post(self, path: str, body: dict[str, Any]) -> Any:
        """POST `body` to an allow-listed path; return the answer's `data`."""
        if path not in _ALLOWED_PATHS:
            # Before signing: nothing about this request is ever produced.
            raise ValueError(f"JLCPCB path {path[:80]!r} is not a component read; refused")
        text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        headers = {
            "Authorization": sign_header(
                app_id=self._app_id,
                access_key=self._access_key,
                secret_key=self._secret_key,
                method="POST",
                path=path,
                body=text,
            ),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        }
        try:
            resp = _post_jlcpcb(_ENDPOINT + path, text.encode(), headers)
        except httpx.TimeoutException as exc:
            raise ProviderUpstreamError(
                NAME, f"JLCPCB upstream unavailable: timed out ({type(exc).__name__})"
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderUpstreamError(
                NAME, f"JLCPCB upstream unavailable: connection failed ({type(exc).__name__})"
            ) from exc
        return self._data(resp)

    def _data(self, resp: httpx.Response) -> Any:
        trace = re.sub(r"[^\w.-]", "", resp.headers.get("J-Trace-ID") or "")[:80]
        where = f" (J-Trace-ID {trace})" if trace else ""
        try:
            doc = resp.json()
        except ValueError:
            doc = None
        said = self._scrub(str(doc.get("message") or "")[:200]) if isinstance(doc, dict) else ""
        if resp.status_code == 429:
            raise _RateLimited()
        if resp.status_code in (401, 403):
            raise ProviderUpstreamError(
                NAME,
                f"JLCPCB auth failed: HTTP {resp.status_code}{where}; check the "
                "App ID, access key and secret key (and JLC's IP whitelist)",
            )
        if resp.status_code != 200:
            raise ProviderUpstreamError(
                NAME,
                f"JLCPCB upstream returned HTTP {resp.status_code}{where}: "
                f"{said or 'no message'}",
            )
        if not isinstance(doc, dict) or type(doc.get("code")) is not int:
            raise ProviderUpstreamError(NAME, f"JLCPCB answer could not be read{where}")
        if doc["code"] == 429:
            raise _RateLimited()
        if doc["code"] != 200 or doc.get("success") is False or doc.get("successful") is False:
            raise ProviderUpstreamError(
                NAME, f"JLCPCB refused (code {doc['code']}){where}: {said or 'no message'}"
            )
        return doc.get("data")

    def _scrub(self, text: str) -> str:
        """JLC's message, with any of our own credentials taken out."""
        for value in (self._secret_key, self._access_key, self._app_id):
            if value and len(value) >= 6:
                text = text.replace(value, "[removed]")
        return text


# ---------------------------------------------------------------------------
# answer -> canonical record
# ---------------------------------------------------------------------------
def library_type(kind: Any, preferred: Any) -> str | None:
    """`base` -> basic; `expand` + preferred flag -> preferred; else extended."""
    if not isinstance(kind, str) or not kind.strip():
        return None
    if kind.strip().lower() == _LIBRARY_BASIC:
        return "basic"
    return "preferred" if preferred is True else "extended"


def _count(value: Any) -> int | None:
    """A whole number of zero or more, else unknown (never a guess)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not number.is_finite() or number < 0 or number != number.to_integral_value():
        return None
    return int(number)


def _price(value: Any) -> str | None:
    """`0.0021` -> `"0.0021"`, never in exponent form; None when unreadable."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not number.is_finite() or number < 0:
        return None
    return format(number.normalize(), "f")


def _text(value: Any, limit: int = 300) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip()[:limit] or None


def record_from_component(item: dict[str, Any]) -> dict[str, Any]:
    """One `getComponentDetailByCode` entry in the canonical record shape.

    Only catalog data goes in `specs`, every key a catalog key
    (`spec_schema_tables.CATALOG_LITERAL_KEYS`), so a secondary refresh
    files all of it under `jlcpcb:` and none of it reaches the Specs tab.
    JLC's `parameters[]` is not read yet: DigiKey and Mouser already
    answer those keys, and an unranked provider could only fill gaps.
    A value that is not exactly readable is left out, not guessed.
    """
    code = normalize_code(item.get("componentCode"))
    specs: list[dict[str, str]] = []

    def add(key: str, value: Any) -> None:
        if value is not None and value != "":
            specs.append({"key": key, "value": str(value)})

    add("JLC P/N", code)
    add("Assembly stock (qty)", _count(item.get("stockCount")))
    add("Library type", library_type(item.get("libraryType"), item.get("preferredComponentFlag")))
    add("Minimum order (qty)", _count(item.get("leastNumber")))
    add("Attrition (qty)", _count(item.get("lossNumber")))
    ranges = item.get("priceRanges") if isinstance(item.get("priceRanges"), list) else []
    tiers: dict[int, str] = {}
    for tier in ranges:
        if not isinstance(tier, dict):
            continue
        qty, price = _count(tier.get("startQuantity")), _price(tier.get("unitPrice"))
        if qty is not None and qty > 0 and price is not None:
            tiers.setdefault(qty, price)
    for qty in sorted(tiers):
        add(f"Unit price ({qty}+)", f"{tiers[qty]} USD")

    return {
        "mpn": _text(item.get("componentModel"), 200),
        "manufacturer": _text(item.get("componentBrandEn"), 200),
        "description": None,
        "category": None,
        "footprint": _text(item.get("componentSpecification"), 200),
        "datasheet_url": _https(item.get("datasheetUrl")),
        "image_url": None,
        "source_url": (
            f"https://jlcpcb.com/parts/componentSearch?searchTxt={code}" if code else None
        ),
        # What the link row records as this provider's id for the part.
        # Every other provider's id is its MPN; JLC's is the C-number.
        "external_id": code,
        "specs": specs,
    }


def _https(value: Any) -> str | None:
    text = _text(value, 1000)
    return text if text and text.lower().startswith("https://") else None
