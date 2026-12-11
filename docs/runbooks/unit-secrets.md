# Runbook: unit secrets (MCU keys)

Audience: engineer / on-call

- **When to run**: provisioning a unit that needs a key; retrieving a key to re-flash or repair a unit; adding, replacing or losing a YubiKey; a recipient was removed from the workspace.
- **Severity**: routine. A lost YubiKey is SEV-3: secrets stay readable with the other key, but the lost key must stop being a recipient of new secrets.
- **Time-to-recovery target**: minutes per unit; `rewrap` takes one YubiKey touch per stored secret.
- **Owner**: workspace owner (holds the YubiKeys).

Unit secrets are stored as age ciphertext encrypted to two or more YubiKey-backed recipients; the server has no key and never decrypts. All crypto runs on the owner's machine in `sm-unit` (`tools/sm_unit/`). Tool reference and YubiKey setup: [`tools/sm_unit/README.md`](../../tools/sm_unit/README.md). Data model: [`../domain/units.md`](../domain/units.md).

## Pre-flight

- `age` (1.1+) and `age-plugin-yubikey` on `PATH`: `age --version`, `age-plugin-yubikey --version`. On Linux `pcscd` must be running.
- `STOCKMANAGER_URL` and `STOCKMANAGER_TOKEN` exported (do not paste the token into a shared terminal log).
- `sm-unit recipients` lists at least two recipients. If it lists one, stop: register the second key first (step "Add a YubiKey").
- The identity file (`~/.config/sm-unit/identities.txt` or `$SM_UNIT_IDENTITY`) lists the identities of the keys you hold.

## Steps

### Store a key for a new unit

1. Generate and store in one go; the plaintext stays in memory unless you ask for a file:
   ```
   sm-unit secret put <CODE> --kind mcu_key --generate 32 -o /dev/shm/<CODE>.key
   ```
   or store a key the flashing tool produced: `flash-tool --emit-key | sm-unit secret put <CODE> --kind mcu_key --stdin`.
2. Flash the key, then delete any `-o` file: `shred -u /dev/shm/<CODE>.key` (`/dev/shm` is RAM-backed; prefer it to a disk path).
3. Record the flash: `sm-unit fw <CODE> --version <VERSION> --image <IMAGE> --station <STATION>`.

### Retrieve a key

1. `sm-unit secret get <CODE> --kind mcu_key | <TOOL> --key-stdin` (touch the YubiKey when it blinks). Use `-o FILE` only when the consumer cannot read stdin; the file is created 0600 and must be deleted after use.

### Add a YubiKey (or replace one)

1. Set up the new key per the README ("YubiKey setup") and register its recipient in the workspace.
2. `sm-unit rewrap --dry-run` lists every current secret whose recipient set differs from the registered one.
3. `sm-unit rewrap` (one touch per secret). Each secret gets a new version encrypted to the full current set; the old version is marked superseded. Re-running is safe: secrets already on the current set are skipped.

### Lose a YubiKey

1. Remove the lost key's recipient from the workspace so no new secret is encrypted to it: Settings → Secret recipients → Archive, or `DELETE /api/secret-recipients/{id}` (owner/admin). Archiving keeps the row, so old versions still name it.
2. Register a replacement key (see above) so the set is back to two or more.
3. `sm-unit rewrap`. New versions exclude the lost key.
4. Superseded versions stay in the database and are still encrypted to the lost key. A YubiKey requires its PIN and enforces a retry limit, so a found key is not an immediate disclosure; if the risk is unacceptable, rotate the affected MCU keys on the devices themselves (re-flash with `secret put --generate`).

## Verification

- `sm-unit secret list <CODE>` shows exactly one `current` row per kind/label, with every registered recipient.
- `sm-unit rewrap --dry-run` reports `0 secret(s) need rewrapping`.
- `sm-unit secret get <CODE> --kind mcu_key --hex` with only the backup key inserted decrypts.

## Rollback

- A wrong secret stored: `secret put` the right one with the same kind/label; the wrong version is superseded, not deleted. The server offers no delete for a superseded version; only a hard delete of the unit removes it ([server-side runbook](unit-secrets-server.md)).
- `rewrap` interrupted: re-run it; finished secrets are skipped.

## Post-mortem prompts

- Did both keys decrypt in the verification step?
- Was any plaintext written to a disk path instead of `/dev/shm` or a pipe?
- What edit would have helped?
