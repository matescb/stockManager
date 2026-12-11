"""``sm-unit`` command line: unit secrets, firmware/test/state events, show.

Environment:

* ``STOCKMANAGER_URL``   base URL, e.g. ``https://parts.example.com``
* ``STOCKMANAGER_TOKEN`` API bearer token (never printed)
* ``SM_UNIT_IDENTITY``   age identity file for ``secret get`` / ``rewrap``
* ``SM_UNIT_STATION``    default ``--station`` for events
* ``SM_UNIT_AGE``        path to the ``age`` binary (default: ``age`` on PATH)
* ``SM_UNIT_RECIPIENTS`` trusted recipient list (default:
  ``~/.config/sm-unit/recipients.txt``)

Who a secret is encrypted to comes from the server, so ``secret put`` and
``rewrap`` only encrypt when every recipient the server lists is also in
the local trusted list (``sm-unit recipients --trust`` writes it, after a
human has checked each key). A key added on the server, by anyone, is
refused by name until it is trusted here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets as _secrets
import sys
import unicodedata
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import __version__
from .agecrypt import MIN_RECIPIENTS, Age, check_recipient
from .api import PAGE_LIMIT, CliError, Client, report_mime_type

UNIT_STATES = (
    "received", "assembled", "flashed", "tested", "installed",
    "deployed", "returned", "repair", "scrapped",
)
MAX_GENERATE_BYTES = 4096
# The server's attachment cap (MAX_UPLOAD_BYTES) is the real limit; this only
# stops an obviously wrong file before it is read into memory and sent.
MAX_REPORT_BYTES = 25 * 1024 * 1024
DEFAULT_IDENTITY = Path("~/.config/sm-unit/identities.txt")
DEFAULT_TRUSTED = Path("~/.config/sm-unit/recipients.txt")
# Unicode categories never written to a terminal as they are: C0/C1
# controls (ESC, CSI), format characters (bidi overrides), surrogates,
# private use and unassigned.
_CONTROL_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})


# -- helpers ---------------------------------------------------------------


def _printable(text: str) -> str:
    """``text`` with every control character shown as ``\\xNN``.

    Unit names, labels, recipient names and error messages come from the
    server. Written raw, an escape sequence in one of them could repaint
    the terminal (hide the ``UNTRUSTED`` mark, fake a prompt), and a
    newline could forge a whole extra row. Every message here is one
    line, so tab (the column separator) is the only control character
    let through.
    """
    return "".join(
        ch
        if ch == "\t" or unicodedata.category(ch) not in _CONTROL_CATEGORIES
        else ch.encode("unicode_escape").decode("ascii")
        for ch in text
    )


def _out(text: str = "") -> None:
    sys.stdout.write(_printable(text) + "\n")


def _err(text: str) -> None:
    sys.stderr.write(_printable(text) + "\n")


def _print_json(data: Any) -> None:
    # `ensure_ascii` (the default) already escapes every control and
    # non-ASCII character inside the strings; the newlines are json's own.
    sys.stdout.write(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")


def _identity(args: argparse.Namespace) -> Path:
    raw = args.identity or os.environ.get("SM_UNIT_IDENTITY") or str(DEFAULT_IDENTITY)
    return Path(raw).expanduser()


def _recipient_ids(meta: dict) -> set[str]:
    """Secret metadata lists recipients as ids or as ``{id, name}`` objects."""
    out: set[str] = set()
    for r in meta.get("recipients") or []:
        out.add(str(r.get("id")) if isinstance(r, dict) else str(r))
    return out


def _recipient_names(meta: dict) -> str:
    names = [
        str(r.get("name") or r.get("id")) if isinstance(r, dict) else str(r)
        for r in meta.get("recipients") or []
    ]
    return ",".join(names)


def _current_recipients(client: Client) -> list[dict]:
    recips = [r for r in client.recipients() if r.get("age_recipient")]
    if len(recips) < MIN_RECIPIENTS:
        raise CliError(
            f"the workspace has {len(recips)} secret recipient(s); at least {MIN_RECIPIENTS} "
            "are required. Register a second YubiKey first (docs/runbooks/unit-secrets.md)."
        )
    return recips


def _trust_file() -> Path:
    return Path(os.environ.get("SM_UNIT_RECIPIENTS") or str(DEFAULT_TRUSTED)).expanduser()


def _load_trusted() -> set[str] | None:
    """Trusted ``age1…`` keys, one per line (``#`` comments); None if no file."""
    path = _trust_file()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CliError(f"cannot read trusted recipient list {path}: {exc.strerror}") from None
    keys: set[str] = set()
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            keys.add(line.split()[0].lower())
    return keys


def _describe(r: dict) -> str:
    return f"{r.get('name')} ({r.get('age_recipient')})"


def _untrusted(recips: list[dict]) -> list[dict] | None:
    """Recipients not in the trusted list; None when there is no list at all."""
    trusted = _load_trusted()
    if trusted is None:
        return None
    return [r for r in recips if str(r["age_recipient"]).lower() not in trusted]


def _require_trusted(recips: list[dict]) -> None:
    """Refuse to encrypt to a key nobody checked on this machine.

    The recipient list comes from the server; whoever can change it (an
    admin, a leaked token before that was refused, a database write)
    would otherwise be added silently to every secret encrypted here.
    """
    untrusted = _untrusted(recips)
    if untrusted is None:
        raise CliError(
            f"no trusted recipient list at {_trust_file()}. Check every key that "
            "`sm-unit recipients` prints against your YubiKeys (`age-plugin-yubikey "
            "--list`), then run `sm-unit recipients --trust`."
        )
    if untrusted:
        raise CliError(
            "refusing to encrypt: the server lists recipient(s) you have not trusted: "
            + "; ".join(_describe(r) for r in untrusted)
            + ". If you added them, verify each key and run `sm-unit recipients --trust`; "
            "if not, someone changed the workspace's recipients "
            "(docs/runbooks/unit-secrets.md)."
        )


def _write_trusted(recips: list[dict]) -> Path:
    path = _trust_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lines = ["# sm-unit trusted secret recipients: one age key per line, then a comment"]
    for r in recips:
        # The key must be a well-formed recipient and the comment one
        # line: a newline in a server-supplied name would otherwise add a
        # second, unreviewed key to this file.
        check_recipient(str(r["age_recipient"]))
        lines.append(_printable(f"{r['age_recipient']}  # {r.get('name')} ({r.get('id')})"))
    try:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as exc:
        raise CliError(f"cannot write {path}: {exc.strerror}") from None
    return path


def _write_private(path: Path, data: bytes, *, force: bool) -> None:
    """Write ``data`` to a new file created with mode 0600.

    O_EXCL so an existing file (whose mode we did not choose) is never
    written into; ``--force`` removes it first. O_NOFOLLOW so a planted
    symlink cannot redirect the plaintext.
    """
    if force and (path.exists() or path.is_symlink()):
        path.unlink()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        raise CliError(f"{path} already exists; pass --force to replace it") from None
    except OSError as exc:
        raise CliError(f"cannot create {path}: {exc.strerror}") from None
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, data)
    finally:
        os.close(fd)


def _emit_plaintext(data: bytes, args: argparse.Namespace) -> None:
    if args.output and args.output != "-":
        _write_private(Path(args.output), data, force=args.force)
        _err(f"wrote {len(data)} bytes to {args.output} (mode 0600)")
        return
    if args.hex:
        sys.stdout.write(data.hex() + "\n")
        sys.stdout.flush()
        return
    if sys.stdout.isatty():
        raise CliError("refusing to write raw secret bytes to a terminal; use --hex or -o FILE")
    sys.stdout.flush()
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _pick_secret(metas: list[dict], args: argparse.Namespace) -> dict:
    if args.id:
        for m in metas:
            if str(m.get("id")) == args.id:
                return m
        raise CliError(f"no secret with id {args.id} on unit {args.code}")
    current = [
        m for m in metas
        if m.get("kind") == args.kind and not m.get("superseded_at")
        and (args.label is None or m.get("label") == args.label)
    ]
    if not current:
        raise CliError(f"unit {args.code} has no current '{args.kind}' secret")
    if len(current) > 1:
        labels = ", ".join(repr(m.get("label")) for m in current)
        raise CliError(f"unit {args.code} has {len(current)} current '{args.kind}' secrets "
                       f"(labels {labels}); pass --label or --id")
    return current[0]


# -- commands --------------------------------------------------------------


def cmd_recipients(client: Client, age: Age, args: argparse.Namespace) -> int:
    recips = client.recipients()
    keyed = [r for r in recips if r.get("age_recipient")]
    if args.json:
        _print_json(recips)
    else:
        untrusted = None if args.trust else _untrusted(keyed)
        flagged = {id(r) for r in untrusted or []}
        for r in recips:
            mark = "\tUNTRUSTED" if id(r) in flagged else ""
            _out(f"{r.get('id')}\t{r.get('name')}\t{r.get('age_recipient')}{mark}")
        if untrusted is None and not args.trust:
            _err(f"note: no trusted recipient list at {_trust_file()} yet; check each key, "
                 "then run `sm-unit recipients --trust`")
        elif flagged:
            _err(f"warning: {len(flagged)} recipient(s) not in {_trust_file()}; "
                 "`secret put` and `rewrap` refuse until you verify and --trust them")
    if len(recips) < MIN_RECIPIENTS:
        _err(f"warning: fewer than {MIN_RECIPIENTS} recipients; `secret put` will refuse")
    if args.trust:
        path = _write_trusted(keyed)
        _err(f"trusted these {len(keyed)} recipient(s) in {path}")
    return 0


def _read_plaintext(args: argparse.Namespace) -> bytes:
    if args.generate is not None:
        if not 1 <= args.generate <= MAX_GENERATE_BYTES:
            raise CliError(f"--generate takes 1..{MAX_GENERATE_BYTES} bytes")
        return _secrets.token_bytes(args.generate)
    if args.stdin:
        data = sys.stdin.buffer.read()
    else:
        try:
            data = Path(args.file).read_bytes()
        except OSError as exc:
            raise CliError(f"cannot read {args.file}: {exc.strerror}") from None
    if not data:
        raise CliError("the secret is empty; refusing to store it")
    return data


def cmd_secret_put(client: Client, age: Age, args: argparse.Namespace) -> int:
    if args.output and args.generate is None:
        raise CliError("-o is only for --generate (the other sources already have the plaintext)")
    recips = _current_recipients(client)
    _require_trusted(recips)
    plaintext = _read_plaintext(args)
    armored = age.encrypt(plaintext, [r["age_recipient"] for r in recips])
    stored = client.put_secret(
        args.code, kind=args.kind, label=args.label, ciphertext=armored,
        recipient_ids=[str(r["id"]) for r in recips],
    )
    names = ", ".join(str(r.get("name")) for r in recips)
    sid = (stored or {}).get("id")
    _err(f"stored {args.kind} secret {sid} on {args.code}, encrypted to {len(recips)} keys ({names})")
    if args.generate is not None and args.output:
        _emit_plaintext(plaintext, args)
    return 0


def cmd_secret_list(client: Client, age: Age, args: argparse.Namespace) -> int:
    metas = client.secrets(args.code)
    if args.json:
        _print_json(metas)
        return 0
    for m in metas:
        state = f"superseded {m['superseded_at']}" if m.get("superseded_at") else "current"
        _out("\t".join([
            str(m.get("id")), str(m.get("kind")), str(m.get("label") or "-"),
            _recipient_names(m), str(m.get("created_at")), state,
        ]))
    return 0


def cmd_secret_get(client: Client, age: Age, args: argparse.Namespace) -> int:
    identity = _identity(args)
    meta = _pick_secret(client.secrets(args.code), args)
    armored = client.ciphertext(args.code, str(meta["id"]))
    _err(f"decrypting {meta.get('kind')} secret {meta.get('id')} (touch your YubiKey if it blinks)")
    _emit_plaintext(age.decrypt(armored, identity), args)
    return 0


def _rewrap_unit(client: Client, age: Age, code: str, recips: list[dict],
                 args: argparse.Namespace) -> int:
    want = {str(r["id"]) for r in recips}
    count = 0
    for meta in client.secrets(code):
        if meta.get("superseded_at") or _recipient_ids(meta) == want:
            continue
        count += 1
        what = f"{code} {meta.get('kind')}/{meta.get('label') or '-'} ({meta.get('id')})"
        if args.dry_run:
            target = ",".join(str(r.get("name")) for r in recips)
            _out(f"would rewrap {what}: {_recipient_names(meta)} -> {target}")
            continue
        plaintext = age.decrypt(client.ciphertext(code, str(meta["id"])), _identity(args))
        armored = age.encrypt(plaintext, [r["age_recipient"] for r in recips])
        client.put_secret(code, kind=meta["kind"], label=meta.get("label"),
                          ciphertext=armored, recipient_ids=sorted(want))
        _out(f"rewrapped {what}")
    return count


def cmd_rewrap(client: Client, age: Age, args: argparse.Namespace) -> int:
    recips = _current_recipients(client)
    flagged = {id(r) for r in (_untrusted(recips) or [])}
    _err(f"target recipients ({len(recips)}):")
    for r in recips:
        _err(f"  {_describe(r)}" + ("  UNTRUSTED" if id(r) in flagged else ""))
    if not args.dry_run:
        _require_trusted(recips)
    elif flagged:
        _err(f"warning: {len(flagged)} target recipient(s) are not trusted; a real "
             "rewrap will refuse until you verify and `sm-unit recipients --trust` them")
    if args.unit:
        codes = [args.unit]
    else:
        listed = list(client.iter_units())
        if len(listed) >= PAGE_LIMIT:
            _err(f"warning: the unit list stops at {PAGE_LIMIT}; "
                 "re-run with --unit for any unit not covered")
        codes = [u["code"] for u in listed if u.get("code")]
    total = sum(_rewrap_unit(client, age, code, recips, args) for code in codes)
    verb = "need rewrapping" if args.dry_run else "rewrapped"
    _err(f"{total} secret(s) {verb} across {len(codes)} unit(s)")
    return 0


def _post_event(
    client: Client, args: argparse.Namespace, kind: str, payload: dict, comment: str | None = None
) -> int:
    """``POST /api/units/by-code/{code}/events`` — the station route.

    The server requires an ``idempotency_key``; without ``--idempotency-key``
    a fresh one is made per invocation and printed, so a run that lost its
    answer can be repeated with that key and is not recorded twice.
    """
    key = args.idempotency_key or f"sm-unit-{uuid.uuid4()}"
    event: dict[str, Any] = {"kind": kind, "payload": payload, "idempotency_key": key}
    station = args.station or os.environ.get("SM_UNIT_STATION")
    for name, value in (("station", station), ("occurred_at", args.occurred_at),
                        ("comment", comment)):
        if value:
            event[name] = value
    result = client.post_event(args.code, event)
    if args.json:
        _print_json(result)
        return 0
    recorded = (result or {}).get("event") or {}
    replayed = " (already recorded; not repeated)" if (result or {}).get("replayed") else ""
    _err(f"recorded {kind} on {args.code}"
         + (f" (event {recorded['id']})" if recorded.get("id") else "")
         + f", idempotency key {key}{replayed}")
    return 0


def cmd_fw(client: Client, age: Age, args: argparse.Namespace) -> int:
    payload: dict[str, Any] = {"fw_version": args.version}
    digest = args.sha256
    if args.image:
        try:
            digest = hashlib.sha256(Path(args.image).read_bytes()).hexdigest()
        except OSError as exc:
            raise CliError(f"cannot read {args.image}: {exc.strerror}") from None
    if digest:
        digest = digest.lower()
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise CliError("--sha256 must be 64 hex characters")
        payload["fw_image_sha256"] = digest
    if args.tool:
        payload["tool"] = args.tool
    if args.failed:
        # Recorded as history; the unit's cached firmware stays what it was.
        payload["result"] = "fail"
    return _post_event(client, args, "fw_flashed", payload)


def cmd_test(client: Client, age: Age, args: argparse.Namespace) -> int:
    payload: dict[str, Any] = {"result": args.result, "name": args.name}
    if args.summary:
        payload["summary"] = args.summary
    if args.report:
        path = Path(args.report)
        try:
            size = path.stat().st_size
            if size > MAX_REPORT_BYTES:
                raise CliError(f"--report is {size} bytes; the limit is {MAX_REPORT_BYTES}")
            raw = path.read_bytes()
        except OSError as exc:
            raise CliError(f"cannot read {args.report}: {exc.strerror}") from None
        # Uploaded first as an attachment on the unit (PDF, PNG, JPEG or WebP);
        # the event names it by id.
        mime = report_mime_type(raw)
        if mime is None:
            raise CliError("--report must be a PDF, PNG, JPEG or WebP file")
        attachment = client.upload_attachment(
            args.code, filename=path.name, content=raw, mime_type=mime
        )
        payload["attachment_id"] = str((attachment or {}).get("id"))
    return _post_event(client, args, "test_result", payload)


def cmd_state(client: Client, age: Age, args: argparse.Namespace) -> int:
    return _post_event(client, args, "state_changed", {"to": args.state}, comment=args.note)


_SHOW_FIELDS = ("code", "kind", "state", "hw_revision", "fw_version", "fw_image_sha256", "note")


def _label(obj: Any) -> str:
    if isinstance(obj, dict):
        return str(obj.get("code") or obj.get("name") or obj.get("mpn") or obj.get("id"))
    return str(obj)


def cmd_show(client: Client, age: Age, args: argparse.Namespace) -> int:
    unit = client.unit(args.code)
    if args.json:
        _print_json(unit)
        return 0
    for key in _SHOW_FIELDS:
        if unit.get(key) not in (None, ""):
            _out(f"{key:16} {unit[key]}")
    for key in ("part", "parent", "whereabouts", "effective_whereabouts"):
        if unit.get(key):
            _out(f"{key:16} {_label(unit[key]) if key != 'whereabouts' else json.dumps(unit[key])}")
    for ident in unit.get("identifiers") or []:
        _out(f"{'identifier':16} {ident.get('kind')}={ident.get('value')}")
    for child in unit.get("children") or []:
        _out(f"{'child':16} {_label(child)} ({child.get('kind', '?')}, {child.get('state', '?')})"
             if isinstance(child, dict) else f"{'child':16} {child}")
    return 0


# -- argument parsing ------------------------------------------------------


def _event_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument("--station", help="station name (default: $SM_UNIT_STATION)")
    p.add_argument("--occurred-at", help="ISO-8601 time the event happened (default: now)")
    p.add_argument("--idempotency-key", help="retry-safe key; a repeat is not recorded twice")
    p.add_argument("--json", action="store_true", help="print the server's answer as JSON")


def _identity_opt(p: argparse.ArgumentParser) -> None:
    # SUPPRESS so a subcommand without the flag keeps the top-level value.
    p.add_argument("--identity", default=argparse.SUPPRESS, help="age identity file")


def _output_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument("-o", "--output", help="write the plaintext to FILE (created 0600)")
    p.add_argument("--force", action="store_true", help="replace an existing -o FILE")
    p.add_argument("--hex", action="store_true", help="print the plaintext as hex on stdout")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sm-unit",
        description="stockManager units: age-encrypted secrets, firmware/test/state events.",
        epilog="Environment: STOCKMANAGER_URL, STOCKMANAGER_TOKEN, SM_UNIT_IDENTITY, "
        "SM_UNIT_STATION, SM_UNIT_AGE, SM_UNIT_RECIPIENTS. See tools/sm_unit/README.md.",
    )
    p.add_argument("--version", action="version", version=f"sm-unit {__version__}")
    p.add_argument("--identity", help="age identity file (default: $SM_UNIT_IDENTITY or "
                   f"{DEFAULT_IDENTITY})")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("recipients", help="list the workspace's secret recipients")
    r.add_argument("--json", action="store_true")
    r.add_argument("--trust", action="store_true",
                   help="after checking every key, record this list as the trusted one "
                   "($SM_UNIT_RECIPIENTS or ~/.config/sm-unit/recipients.txt)")
    r.set_defaults(func=cmd_recipients)

    s = sub.add_parser("secret", help="store, list and fetch encrypted unit secrets")
    ssub = s.add_subparsers(dest="secret_command", required=True)
    put = ssub.add_parser("put", help="encrypt locally and upload")
    put.add_argument("code")
    put.add_argument("--kind", required=True, help="e.g. mcu_key")
    put.add_argument("--label")
    src = put.add_mutually_exclusive_group(required=True)
    src.add_argument("--file", help="read the plaintext from FILE")
    src.add_argument("--stdin", action="store_true", help="read the plaintext from stdin")
    src.add_argument("--generate", type=int, metavar="N", help="generate N random bytes")
    _output_opts(put)
    put.set_defaults(func=cmd_secret_put)

    lst = ssub.add_parser("list", help="list secret metadata (no plaintext)")
    lst.add_argument("code")
    lst.add_argument("--json", action="store_true")
    lst.set_defaults(func=cmd_secret_list)

    get = ssub.add_parser("get", help="download and decrypt with your YubiKey")
    get.add_argument("code")
    get.add_argument("--kind", required=True)
    get.add_argument("--label")
    get.add_argument("--id", help="a specific secret version")
    _output_opts(get)
    _identity_opt(get)
    get.set_defaults(func=cmd_secret_get)

    rw = sub.add_parser("rewrap", help="re-encrypt stored secrets to the current recipients")
    rw.add_argument("--unit", help="only this unit (default: every unit)")
    rw.add_argument("--dry-run", action="store_true")
    _identity_opt(rw)
    rw.set_defaults(func=cmd_rewrap)

    fw = sub.add_parser("fw", help="record a firmware flash")
    fw.add_argument("code")
    fw.add_argument("--version", required=True, dest="version")
    dig = fw.add_mutually_exclusive_group()
    dig.add_argument("--sha256", help="image SHA-256 (hex)")
    dig.add_argument("--image", help="compute the SHA-256 of this image file")
    fw.add_argument("--tool", help="what flashed it, e.g. 'nrfjprog 10.24'")
    fw.add_argument("--failed", action="store_true",
                    help="the flash failed (recorded; the unit keeps its old firmware)")
    _event_opts(fw)
    fw.set_defaults(func=cmd_fw)

    t = sub.add_parser("test", help="record a test result")
    t.add_argument("code")
    t.add_argument("--result", required=True, choices=("pass", "fail"))
    t.add_argument("--name", required=True, help="which test, e.g. 'functional v3'")
    t.add_argument("--summary", help="one line about the result (max 2000 characters)")
    t.add_argument("--report", help="attach a report file (PDF, PNG, JPEG or WebP)")
    _event_opts(t)
    t.set_defaults(func=cmd_test)

    st = sub.add_parser("state", help="record a state change")
    st.add_argument("code")
    st.add_argument("state", choices=UNIT_STATES)
    st.add_argument("--note", help="stored as the event's comment")
    _event_opts(st)
    st.set_defaults(func=cmd_state)

    sh = sub.add_parser("show", help="show a unit")
    sh.add_argument("code")
    sh.add_argument("--json", action="store_true")
    sh.set_defaults(func=cmd_show)
    return p


def main(
    argv: list[str] | None = None,
    *,
    client_factory: Callable[[], Client] = Client.from_env,
    age: Age | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(client_factory(), age or Age(), args)
    except CliError as exc:
        _err(f"sm-unit: error: {exc}")
        return exc.exit_code
    except KeyboardInterrupt:
        _err("sm-unit: interrupted")
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
