# sm-unit

Audience: engineer (the workspace owner and flashing/test stations)

Command-line tool for stockManager units: stores per-unit secrets (MCU keys) encrypted to the owner's YubiKeys, and records firmware, test and state events. Not a general API client; the web app and MCP cover everything else.

The server never holds a key that can open a unit secret. `sm-unit` encrypts on your machine with [`age`](https://age-encryption.org) to every registered recipient and uploads only the ASCII-armored ciphertext; decryption needs one of the YubiKeys. Design: `docs/domain/units.md` and ADR-0038 (units). Operating procedures: [`docs/runbooks/unit-secrets.md`](../../docs/runbooks/unit-secrets.md).

## Install

Python 3.10+, standard library only. Needs the `age` binary (1.1+, plugin support) and, for YubiKeys, `age-plugin-yubikey` on `PATH`.

```
sudo apt install age            # or: brew install age
cargo install age-plugin-yubikey   # or your distro's package; needs pcscd running on Linux
pipx install ./tools/sm_unit    # or: pip install --user ./tools/sm_unit
sm-unit --help
```

Without installing: `cd tools/sm_unit && python -m sm_unit --help`.

## Configuration

| Variable | Meaning |
|---|---|
| `STOCKMANAGER_URL` | Base URL, e.g. `https://parts.example.com` (`/api` is appended). Plain `http://` is refused except to localhost. |
| `STOCKMANAGER_TOKEN` | API bearer token for the workspace. Sent only in the `Authorization` header; never printed. Mint it with `"scope": "secrets"` for the secret commands, `"scope": "station"` for bench events. |
| `SM_UNIT_IDENTITY` | age identity file for `secret get` / `rewrap`. Default `~/.config/sm-unit/identities.txt`; `--identity FILE` overrides. |
| `SM_UNIT_STATION` | Default `--station` for `fw` / `test` / `state` events. |
| `SM_UNIT_AGE` | Path to the `age` binary if it is not `age` on `PATH`. |
| `SM_UNIT_RECIPIENTS` | Trusted recipient list. Default `~/.config/sm-unit/recipients.txt`; written by `sm-unit recipients --trust`. |
| `SM_UNIT_AGE_PLUGINS` | Extra age plugin names recipients may use, comma-separated. Default: only `yubikey`. A recipient naming any other plugin is refused, because `age` would run `age-plugin-<name>` from `PATH`. |

Redirects are refused: Python's `urllib` would re-send the `Authorization` header to the redirect target. Point `STOCKMANAGER_URL` at the final address.

## YubiKey setup

Do this once per key, for at least two keys (a daily key and a backup kept elsewhere). The server refuses a secret encrypted to fewer than two recipients, and so does `sm-unit`.

1. Insert the key and generate an age identity in a PIV slot:

   ```
   age-plugin-yubikey --generate --name sm-unit-main --touch-policy always --pin-policy once
   ```

   It prints a **recipient** (`age1yubikey1…`, public) and writes nothing to disk. Interactive mode (`age-plugin-yubikey` with no flags) asks the same questions. Repeat with the backup key (`--name sm-unit-backup`).

2. Build the identity file. The private key never leaves the YubiKey; an identity line (`AGE-PLUGIN-YUBIKEY-1…`) only says which key and slot to ask, so one file can list both keys:

   ```
   mkdir -p ~/.config/sm-unit && chmod 700 ~/.config/sm-unit
   age-plugin-yubikey --identity >> ~/.config/sm-unit/identities.txt   # with each key inserted in turn
   chmod 600 ~/.config/sm-unit/identities.txt
   ```

   `age` tries each identity; whichever key is plugged in answers (PIN once per session, touch per decryption).

3. Register both recipients (`age-plugin-yubikey --list` prints them) in the workspace's secret-recipient list: Settings → Secret recipients in the app, or `POST /api/secret-recipients {name, age_recipient}` (owner/admin). `sm-unit recipients` lists what is registered.

4. Check: `sm-unit recipients` shows both keys. Compare each `age1yubikey1…` it prints with `age-plugin-yubikey --list`, then record them as trusted on this machine: `sm-unit recipients --trust`. Do this on every machine that runs `secret put` or `rewrap` (each flashing station too).

### Trusted recipients

The server says who a secret is encrypted to, so a key added to the workspace's list — by an admin, or by anyone who got database write access — would otherwise be added silently to every secret encrypted afterwards. `secret put` and `rewrap` therefore encrypt only when every recipient the server lists is also in the local trusted list (`$SM_UNIT_RECIPIENTS`, default `~/.config/sm-unit/recipients.txt`: one `age1…` key per line, `#` comments). A recipient not on it is refused by name and key; `sm-unit recipients` marks it `UNTRUSTED`. After adding a YubiKey yourself, check the new key and re-run `sm-unit recipients --trust`. If you did not add it, do not trust it: archive it in Settings → Secret recipients and treat it as an incident. Adding and archiving recipients needs a browser session; an API token gets `403`.

A software key works too (`age-keygen -o key.txt`, recipient from `age-keygen -y key.txt`) and is what the tests use; for real unit keys use YubiKeys.

## Commands

```
sm-unit recipients                                   # registered recipients (UNTRUSTED marked)
sm-unit recipients --trust                           # record them as trusted, after checking
sm-unit secret put SM-0042 --kind mcu_key --generate 32 [-o key.bin]
sm-unit secret put SM-0042 --kind mcu_key --label aes --file key.bin
some-tool | sm-unit secret put SM-0042 --kind mcu_key --stdin
sm-unit secret list SM-0042                          # metadata only
sm-unit secret get SM-0042 --kind mcu_key -o key.bin # touch the YubiKey; file is 0600
sm-unit secret get SM-0042 --kind mcu_key | flash-tool --key-stdin
sm-unit secret get SM-0042 --kind mcu_key --hex      # to a terminal
sm-unit rewrap [--unit SM-0042] [--dry-run]          # after the recipient set changed
sm-unit fw SM-0042 --version 1.4.0 --image build/app.bin --tool nrfjprog --station bench-1
sm-unit fw SM-0042 --version 1.5.0 --failed           # recorded; firmware stays 1.4.0
sm-unit test SM-0042 --result pass --name functional --summary "42/42" --report report.pdf
sm-unit state SM-0042 deployed --note "site A"
sm-unit show SM-0042 [--json]
```

Plaintext handling:

- It reaches `age` only through a pipe; it is never a command-line argument, never in a temporary file, never in an error message.
- It touches disk only with an explicit `-o FILE`, created with `O_EXCL | O_NOFOLLOW` and mode 0600; an existing file is refused unless `--force`.
- Raw bytes are not written to a terminal; use `--hex`, a pipe, or `-o`.
- `--generate N` uses `secrets.token_bytes(N)` (1..4096). With `-o`, the file is written only after the upload succeeded.

`--kind` and `--label` select a secret; a unit may hold one current secret per (kind, label). `secret get` takes the current (not superseded) version; `--id` selects a specific version. `rewrap` decrypts and re-encrypts every current secret whose recipient set differs from the registered one and uploads it as a new version (the server marks the old one superseded); it needs a YubiKey touch per secret and is safe to re-run.

Events go to the station route (`POST /api/units/by-code/{code}/events`), so a `station`-scoped token is enough for `fw`, `test`, `state` and `show`; the `secret` commands and `rewrap` need a token minted with `"scope": "secrets"` (an ordinary full token is refused there, and a secrets token can do nothing else, so `fw`/`test`/`state` use a separate station token). Events carry `--station`, `--occurred-at` (ISO-8601 with an offset, within 7 days back and 5 minutes ahead of the server clock) and `--idempotency-key`. The server requires a key: without the flag a fresh `sm-unit-<uuid>` is sent and printed, and re-running with that key is recorded once. Payloads (the server's rules, `backend/app/domain/units/payloads.py`):

| Command | `kind` | `payload` |
|---|---|---|
| `fw` | `fw_flashed` | `{fw_version, fw_image_sha256?, tool?, result?: fail}` — a failed flash leaves the cached firmware unchanged |
| `test` | `test_result` | `{result: pass\|fail, name, summary?, attachment_id?}` — `--report` (PDF, PNG, JPEG or WebP) is uploaded first to `POST /units/by-code/{code}/attachments` and named by `attachment_id` |
| `state` | `state_changed` | `{to}`; `--note` is the event's `comment` |

Exit codes: 0 ok, 1 error (message on stderr), 2 usage.

## REST contract

All under `$STOCKMANAGER_URL/api`, bearer token, `{data, status}` envelope:

| Call | Route |
|---|---|
| recipients | `GET /secret-recipients` → `[{id, name, age_recipient}]` |
| store | `POST /units/by-code/{code}/secrets` `{kind, label, ciphertext, recipient_ids}` |
| list | `GET /units/by-code/{code}/secrets` → `[{id, kind, label, recipients, created_at, superseded_at}]` |
| fetch | `GET /units/by-code/{code}/secrets/{id}/ciphertext` → `{ciphertext}` |
| event | `POST /units/by-code/{code}/events` `{kind, payload, idempotency_key, occurred_at?, station?, comment?}` → `{event, replayed}` |
| report | `POST /units/by-code/{code}/attachments` (multipart `file`, `file_type=test_report`) → `{id, …}` |
| show | `GET /units/by-code/{code}` |
| all units (`rewrap` without `--unit`) | `GET /units?limit=1000` → a bare list (at most 1000; the CLI warns at the cap — use `--unit` beyond it) |

## Tests

```
cd tools/sm_unit && python -m pytest -q
```

Unit tests run against an in-process fake server and a fake `age`. `backend/tests/test_sm_unit_contract.py` runs the same commands against the real app routes (part of the backend suite). When `age` and `age-keygen` are installed, a real round trip with two software keys runs as well (skipped otherwise). CI runs them in the `backend-tests` job.
