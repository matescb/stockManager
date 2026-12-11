#!/usr/bin/env python3
"""Copy the canonical KiCad library entries into a stockManager workspace.

Parametric CAD, phase 1 (ADR-0037). Run by the owner on his own PC — the
KiCad libraries are local, so this is NOT a server job and has no
sidecar. Standard library only (Python 3.11+), so it runs without the
backend's virtualenv.

What it does:

1. Reads the entry list (`backend/app/domain/categories/data/
   cad_canonical_entries.toml`, shared with the server's `cad-wire`
   job) and finds
   each symbol / footprint in a local checkout of the official KiCad
   libraries (`kicad-symbols/<Lib>.kicad_symdir/<Name>.kicad_sym`,
   `kicad-footprints/<Lib>.pretty/<Name>.kicad_mod`).
2. Uploads each one through `POST /api/eda/symbols` / `/footprints` with
   `source=canonical`, unless the workspace already holds an active
   entry of that name. The files go up byte-for-byte; the server
   re-emits the bare entry and keeps every property, licence field and
   3D-model reference.
3. With `--wire-categories FILE`, sets each listed category's
   `default_symbol_id` to its class's symbol and maps every package the
   class's footprints carry (`PUT /api/categories/{id}/package-footprints/{pkg}`).

Dry run by default: prints what it would upload and map, and changes
nothing. `--apply` does it. Idempotent: an entry already on the server
is not uploaded again, a mapping already pointing at the right footprint
is not rewritten, and nothing is ever deleted — re-running changes
nothing. An entry whose NAME is already held by a non-canonical row (a
vendor import, a hand upload) is reported and left alone, and is not
wired: the owner decides what that row is.

Auth: an API token in `STOCKMANAGER_TOKEN` (a member token of the target
workspace; the token pins the workspace). Without one, the dry run lists
the local files only.

    STOCKMANAGER_TOKEN=... python3 scripts/cad_canonical_seed.py \\
        --kicad-libs ~/kicad-libs --base-url https://<HOST> \\
        --wire-categories backend/app/domain/categories/data/cad_canonical_wiring.toml
    ... --apply                                                             # do it

The server rate-limits uploads to 20/minute per workspace, so a first
run of ~160 entries takes about nine minutes; a re-run uploads nothing.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomllib

HERE = Path(__file__).resolve().parent
# The data lives in the backend package so the server-side `cad-wire` job
# reads the same list; this script only reads the file.
DATA_DIR = HERE.parent / "backend" / "app" / "domain" / "categories" / "data"
DEFAULT_ENTRIES = DATA_DIR / "cad_canonical_entries.toml"
DEFAULT_WIRING = DATA_DIR / "cad_canonical_wiring.toml"
CANONICAL = "canonical"
# `POST /api/eda/*` allows 20/minute; category writes 30/minute.
UPLOAD_INTERVAL_S = 3.2
WRITE_INTERVAL_S = 2.1
PAGE_LIMIT = 1000
USER_AGENT = "stockmanager-cad-canonical-seed/1.0"


class SeedError(Exception):
    """A problem the run cannot continue past (bad entry list, HTTP error)."""


# ---------------------------------------------------------------------
# Entry list
# ---------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    kind: str  # "symbol" | "footprint"
    library: str
    name: str
    classes: tuple[str, ...] = ()
    packages: tuple[str, ...] = ()

    def path(self, libs: Path) -> Path:
        if self.kind == "symbol":
            folder = libs / "kicad-symbols" / f"{self.library}.kicad_symdir"
            return folder / f"{self.name}.kicad_sym"
        return libs / "kicad-footprints" / f"{self.library}.pretty" / f"{self.name}.kicad_mod"


@dataclass(frozen=True)
class EntryList:
    kicad_version: str
    classes: dict[str, str]
    entries: tuple[Entry, ...]

    def symbol_for(self, cls: str) -> Entry | None:
        return next(
            (e for e in self.entries if e.kind == "symbol" and cls in e.classes), None
        )

    def footprints_for(self, cls: str) -> list[Entry]:
        return [e for e in self.entries if e.kind == "footprint" and cls in e.classes]


def load_entries(path: Path) -> EntryList:
    """Parse and validate the entry list. Raises `SeedError`."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    classes = dict(data.get("classes", {}))
    entries: list[Entry] = []
    for raw in data.get("symbol", []):
        entries.append(
            Entry("symbol", raw["library"], raw["name"], tuple(raw.get("classes", ())))
        )
    for raw in data.get("symbol_series", []):
        for n in range(int(raw["from"]), int(raw["to"]) + 1):
            entries.append(Entry("symbol", raw["library"], raw["pattern"].format(n=n)))
    for raw in data.get("footprint", []):
        entries.append(
            Entry(
                "footprint",
                raw["library"],
                raw["name"],
                tuple(raw.get("classes", ())),
                tuple(raw.get("packages", ())),
            )
        )

    problems: list[str] = []
    seen: set[tuple[str, str]] = set()
    for entry in entries:
        if (entry.kind, entry.name) in seen:
            problems.append(f"{entry.kind} {entry.name} is listed twice")
        seen.add((entry.kind, entry.name))
        problems += [
            f"{entry.kind} {entry.name}: unknown class {c!r}"
            for c in entry.classes
            if c not in classes
        ]
        if entry.kind == "footprint" and entry.classes and not entry.packages:
            problems.append(f"footprint {entry.name} serves a class but maps no package")
    for cls in classes:
        owners = [e.name for e in entries if e.kind == "symbol" and cls in e.classes]
        if len(owners) > 1:
            problems.append(f"class {cls!r} has more than one symbol: {owners}")
        packages: dict[str, str] = {}
        for fp in (e for e in entries if e.kind == "footprint" and cls in e.classes):
            for pkg in fp.packages:
                key = pkg.upper()
                if key in packages:
                    problems.append(
                        f"class {cls!r} maps package {pkg} twice "
                        f"({packages[key]}, {fp.name})"
                    )
                packages[key] = fp.name
    if problems:
        raise SeedError("entry list is invalid:\n  " + "\n  ".join(problems))
    return EntryList(str(data.get("kicad_version", "?")), classes, tuple(entries))


def load_wiring(path: Path, entry_list: EntryList) -> dict[str, str]:
    """`{category name or path: class}` from a `[categories]` TOML table."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    wiring = {str(k): str(v) for k, v in data.get("categories", {}).items()}
    unknown = sorted({cls for cls in wiring.values() if cls not in entry_list.classes})
    if unknown:
        raise SeedError(f"wiring names unknown classes: {', '.join(unknown)}")
    return wiring


# ---------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------


@dataclass
class Response:
    status: int
    body: Any
    headers: dict[str, str] = field(default_factory=dict)


# (method, path, json body, multipart fields, multipart file) -> Response.
Transport = Callable[[str, str, Any, dict[str, str] | None, tuple[str, bytes] | None], Response]


def urllib_transport(base_url: str, token: str) -> Transport:
    """The real transport: `{base_url}{path}` with a Bearer token."""
    base = base_url.rstrip("/")

    def send(method, path, body, form, file):
        headers = {"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}
        data: bytes | None = None
        if file is not None:
            boundary = uuid.uuid4().hex
            data = _multipart(boundary, form or {}, file)
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as resp:  # noqa: S310
                return Response(resp.status, _json(resp.read()), dict(resp.headers))
        except urllib.error.HTTPError as exc:
            return Response(exc.code, _json(exc.read()), dict(exc.headers or {}))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            # Safe to re-run: everything already done is skipped next time.
            raise SeedError(f"{method} {path}: {exc}") from None

    return send


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode() or "null")
    except ValueError:
        return {"raw": raw[:200].decode(errors="replace")}


def _multipart(boundary: str, form: dict[str, str], file: tuple[str, bytes]) -> bytes:
    out = bytearray()
    for key, value in form.items():
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n".encode()
        out += value.encode() + b"\r\n"
    filename, content = file
    out += (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n"
    ).encode()
    out += content + f"\r\n--{boundary}--\r\n".encode()
    return bytes(out)


class Api:
    """The few stockManager calls the seed makes, with 429 back-off and
    pacing under the server's per-workspace write limits."""

    def __init__(self, transport: Transport, *, pace: bool = True, log=print) -> None:
        self._send = transport
        self._pace = pace
        self._last_write = 0.0
        self._log = log

    def _call(self, method, path, body=None, form=None, file=None, interval=0.0) -> Response:
        for _attempt in range(6):
            if self._pace and interval:
                wait = self._last_write + interval - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
            resp = self._send(method, path, body, form, file)
            if interval:
                self._last_write = time.monotonic()
            if resp.status != 429:
                return resp
            retry = float(resp.headers.get("Retry-After") or resp.headers.get("retry-after") or 60)
            self._log(f"  rate limited; waiting {retry:.0f}s")
            if self._pace:
                time.sleep(retry)
        raise SeedError(f"{method} {path}: still rate limited after retries")

    @staticmethod
    def _data(resp: Response, what: str) -> Any:
        if resp.status >= 400:
            code = resp.body.get("code") if isinstance(resp.body, dict) else None
            raise SeedError(f"{what}: HTTP {resp.status} {code or resp.body}")
        return resp.body["data"]

    def list_entries(self, kind: str) -> list[dict]:
        resp = self._call("GET", f"/api/eda/{kind}s?limit={PAGE_LIMIT}")
        rows = self._data(resp, f"list {kind}s")
        if len(rows) >= PAGE_LIMIT:
            # The route has no offset; a truncated list would hide names the
            # seed must not re-upload or wire. Refuse rather than guess.
            raise SeedError(
                f"the workspace has {PAGE_LIMIT}+ active {kind}s and the list is "
                "capped there; archive unused ones or extend the script"
            )
        return rows

    def upload(self, entry: Entry, content: bytes, category_id: str | None) -> Response:
        form = {"name": entry.name, "source": CANONICAL}
        if category_id:
            form["category_id"] = category_id
        suffix = ".kicad_sym" if entry.kind == "symbol" else ".kicad_mod"
        return self._call(
            "POST",
            f"/api/eda/{entry.kind}s",
            form=form,
            file=(entry.name + suffix, content),
            interval=UPLOAD_INTERVAL_S,
        )

    def categories(self) -> list[dict]:
        rows = self._data(
            self._call("GET", f"/api/categories?limit={PAGE_LIMIT}"), "categories"
        )
        if len(rows) >= PAGE_LIMIT:
            raise SeedError(f"the workspace has {PAGE_LIMIT}+ categories; list is capped")
        return rows

    def package_map(self, category_id: str) -> list[dict]:
        resp = self._call("GET", f"/api/categories/{category_id}/package-footprints")
        return self._data(resp, "package map")

    def set_default_symbol(self, category_id: str, symbol_id: str) -> None:
        resp = self._call(
            "PATCH",
            f"/api/categories/{category_id}",
            body={"default_symbol_id": symbol_id},
            interval=WRITE_INTERVAL_S,
        )
        self._data(resp, "set default symbol")

    def map_package(self, category_id: str, package: str, footprint_id: str) -> None:
        resp = self._call(
            "PUT",
            f"/api/categories/{category_id}/package-footprints/{urllib.parse.quote(package)}",
            body={"footprint_id": footprint_id},
            interval=WRITE_INTERVAL_S,
        )
        self._data(resp, f"map package {package}")


# ---------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------


@dataclass
class Report:
    lines: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    def add(self, action: str, text: str) -> None:
        self.counts[action] = self.counts.get(action, 0) + 1
        self.lines.append(f"  {action:<16} {text}")

    def error(self, text: str) -> None:
        self.errors.append(text)
        self.lines.append(f"  {'ERROR':<16} {text}")


def _category_paths(rows: list[dict]) -> dict[str, dict]:
    """Every active category under its full path AND (if unique) its name."""
    by_id = {row["id"]: row for row in rows}

    def path(row: dict) -> str:
        names, seen, current = [], set(), row
        while current is not None and current["id"] not in seen:
            seen.add(current["id"])
            names.append(current["name"])
            current = by_id.get(current.get("parent_id"))
        return " / ".join(reversed(names))

    out: dict[str, dict] = {path(row): row for row in rows}
    names: dict[str, list[dict]] = {}
    for row in rows:
        names.setdefault(row["name"], []).append(row)
    for name, matches in names.items():
        if len(matches) == 1:
            out.setdefault(name, matches[0])
    return out


def run(
    entry_list: EntryList,
    *,
    libs: Path,
    api: Api | None,
    apply: bool,
    wiring: dict[str, str] | None = None,
    library_category: str | None = None,
) -> Report:
    """Upload (and optionally wire) the canonical entries. Pure apart from
    `api` and the file reads, so tests drive it with an in-process API."""
    report = Report()
    contents: dict[tuple[str, str], bytes] = {}
    for entry in entry_list.entries:
        path = entry.path(libs)
        if not path.is_file():
            report.error(f"missing locally: {path}")
            continue
        contents[(entry.kind, entry.name)] = path.read_bytes()
    if report.errors and apply:
        return report
    if api is None:
        for entry in entry_list.entries:
            if (entry.kind, entry.name) in contents:
                report.add("would upload", f"{entry.kind} {entry.library}:{entry.name}")
        return report

    category_rows = api.categories() if (wiring or library_category) else []
    paths = _category_paths(category_rows)
    library_category_id = None
    if library_category:
        if library_category not in paths:
            raise SeedError(f"--library-category {library_category!r} not found")
        library_category_id = paths[library_category]["id"]

    hosted: dict[tuple[str, str], str] = {}  # (kind, name) -> id of a CANONICAL row
    for kind in ("symbol", "footprint"):
        server = {row["name"]: row for row in api.list_entries(kind)}
        for entry in (e for e in entry_list.entries if e.kind == kind):
            key = (kind, entry.name)
            if key not in contents:
                continue
            row = server.get(entry.name)
            if row is not None:
                if row["source"] == CANONICAL:
                    hosted[key] = row["id"]
                    report.add("exists", f"{kind} {entry.name}")
                else:
                    report.add(
                        "name taken",
                        f"{kind} {entry.name} is held by a source={row['source']} "
                        "entry; left alone and not wired",
                    )
                continue
            if not apply:
                report.add("would upload", f"{kind} {entry.library}:{entry.name}")
                continue
            resp = api.upload(entry, contents[key], library_category_id)
            if resp.status in (200, 201) and resp.body["data"]["source"] != CANONICAL:
                # The 200 dedupe answered with somebody else's row (same name
                # and bytes, uploaded as manual or by an importer).
                report.add(
                    "name taken",
                    f"{kind} {entry.name} is held by a source="
                    f"{resp.body['data']['source']} entry; left alone and not wired",
                )
            elif resp.status == 200 and resp.body["data"].get("name") != entry.name:
                # The geometry-twin check answered with ANOTHER canonical
                # entry (`found_existing`). That is not this name: wiring
                # its class to the other entry would give, say, every
                # electrolytic the plain `C` symbol.
                report.add(
                    "twin of another entry",
                    f"{kind} {entry.name} was answered with "
                    f"{resp.body['data'].get('name')!r}; not created and not wired",
                )
            elif resp.status in (200, 201):
                hosted[key] = resp.body["data"]["id"]
                report.add("uploaded" if resp.status == 201 else "exists", f"{kind} {entry.name}")
            else:
                code = resp.body.get("code") if isinstance(resp.body, dict) else resp.body
                report.error(f"upload {kind} {entry.name}: HTTP {resp.status} {code}")

    if wiring:
        _wire(entry_list, api, apply, wiring, paths, hosted, report)
    return report


def _wire(entry_list, api, apply, wiring, paths, hosted, report) -> None:
    for category_ref, cls in wiring.items():
        category = paths.get(category_ref)
        if category is None:
            report.error(f"category {category_ref!r} not found (use its name or full path)")
            continue
        label = f"{category_ref} [{cls}]"
        symbol = entry_list.symbol_for(cls)
        if symbol is not None:
            symbol_id = hosted.get(("symbol", symbol.name))
            if symbol_id is None:
                action = "skipped" if apply else "would set symbol"
                report.add(action, f"{label} -> {symbol.name}")
            elif category.get("default_symbol_id") == symbol_id:
                report.add("symbol ok", f"{label} -> {symbol.name}")
            elif apply:
                api.set_default_symbol(category["id"], symbol_id)
                report.add("set symbol", f"{label} -> {symbol.name}")
            else:
                report.add("would set symbol", f"{label} -> {symbol.name}")

        current = {
            entry["package"].upper(): entry["footprint_id"]
            for entry in api.package_map(category["id"])
            if not entry["inherited"]
        }
        for fp in entry_list.footprints_for(cls):
            fp_id = hosted.get(("footprint", fp.name))
            for package in fp.packages:
                text = f"{label} {package} -> {fp.name}"
                if fp_id is None:
                    report.add("would map" if not apply else "skipped", text)
                elif current.get(package.upper()) == fp_id:
                    report.add("map ok", text)
                elif apply:
                    api.map_package(category["id"], package, fp_id)
                    report.add("mapped", text)
                else:
                    report.add("would map", text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--kicad-libs", required=True, type=Path,
                        help="directory holding kicad-symbols/ and kicad-footprints/")
    parser.add_argument("--entries", type=Path, default=DEFAULT_ENTRIES)
    parser.add_argument("--base-url", default=os.environ.get("STOCKMANAGER_URL"),
                        help="e.g. https://<HOST> (or STOCKMANAGER_URL)")
    parser.add_argument("--wire-categories", type=Path,
                        help="TOML file with a [categories] table: name or path = class")
    parser.add_argument("--library-category",
                        help="file uploaded entries under this existing category")
    parser.add_argument("--apply", action="store_true", help="upload and map (default: dry run)")
    args = parser.parse_args(argv)

    try:
        entry_list = load_entries(args.entries)
        wiring = load_wiring(args.wire_categories, entry_list) if args.wire_categories else None
        token = os.environ.get("STOCKMANAGER_TOKEN")
        api = None
        if token:
            if not args.base_url:
                raise SeedError("--base-url (or STOCKMANAGER_URL) is required with a token")
            api = Api(urllib_transport(args.base_url, token))
        elif args.apply or wiring:
            raise SeedError("STOCKMANAGER_TOKEN is required for --apply and --wire-categories")
        mode = "APPLY" if args.apply else "DRY RUN"
        print(f"cad-canonical-seed — {mode} — KiCad {entry_list.kicad_version}, "
              f"{len(entry_list.entries)} entries")
        report = run(
            entry_list,
            libs=args.kicad_libs.expanduser(),
            api=api,
            apply=args.apply,
            wiring=wiring,
            library_category=args.library_category,
        )
    except SeedError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print("\n".join(report.lines))
    summary = ", ".join(f"{k}: {v}" for k, v in sorted(report.counts.items()))
    print(f"\n{summary or 'nothing to do'}; errors: {len(report.errors)}")
    if not args.apply:
        print("dry run — nothing was changed; re-run with --apply")
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
