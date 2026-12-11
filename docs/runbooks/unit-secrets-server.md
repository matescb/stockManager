# Runbook: unit secrets — server side

Audience: engineer / on-call

- **When to run**: a database dump or backup may have leaked; someone asks "who fetched this unit's key"; a YubiKey is lost and its recipient must stop receiving new secrets; checking that the server still holds no key material.
- **Severity**: routine. A database leak is handled under [incident-response](incident-response.md); for unit secrets alone it is SEV-3 (see "What a database leak exposes").
- **Time-to-recovery target**: minutes to archive a recipient; one YubiKey touch per secret for the `sm-unit rewrap` that follows.
- **Owner**: workspace owner (holds the YubiKeys); on-call for the audit queries.

The operator side — `sm-unit secret put/get`, YubiKey setup, rewrap — is in [unit-secrets](unit-secrets.md). Model: [units domain](../domain/units.md#secrets); routes: [units API](../api/units.md#secrets); decision: [ADR-0038](../adr/0038-units-tracked-items.md#secrets-addendum-alembic-0101).

## What is stored

| Table | Column | Content |
|---|---|---|
| `secret_recipients` | `age_recipient` | age PUBLIC keys (`age1…`, `age1yubikey1…`). Not secret. |
| `unit_secrets` | `ciphertext` | ASCII-armoured age file, encrypted on the owner's machine to ≥ 2 recipients. Every version is kept; `superseded_at` marks the old ones. |
| `unit_secrets` | `kind`, `label` | e.g. `mcu_key` / `app`. Metadata, in clear. |
| `unit_secret_recipients` | — | which recipients each version was encrypted to (as the client declared). |
| `unit_events` | `payload` of `secret_added` | `{kind, label}` only. |
| `audit_log` | `unit_secret.added` / `unit_secret.fetched` | target ids and `kind=…`; never ciphertext. |

The server has no age identity, no YubiKey and no decrypt code path. Nothing
in `backend/` imports an age library. Plaintext keys never reach it: the
CLI encrypts before `POST` and decrypts after `GET`.

## What a database leak exposes

- **Exposed**: which units have which kinds of secret, their labels, when
  each was stored and by whom, the recipients' public keys, and the
  ciphertext itself.
- **Not exposed**: any key. age ciphertext to a YubiKey recipient
  (X25519 / P-256 in `age-plugin-yubikey`) cannot be opened without one of
  the physical YubiKeys and its PIN. There is nothing on the server — in
  the database, `UPLOAD_DIR`, env vars or logs — that decrypts it.
- **Residual risk**: superseded versions stay encrypted to every key they
  were ever encrypted to. If a YubiKey AND a dump are both compromised,
  the keys of every unit that key could read are exposed; the remedy is
  re-keying the devices (re-flash with `sm-unit secret put --generate`),
  not anything on the server.

## Pre-flight

- Owner/admin role in the workspace (recipient changes and ciphertext fetches are refused otherwise).
- For the SQL below: `docker compose -f docker-compose.prod.yml exec db psql -U stockmgr stockmgr` on the VPS (read-only queries; no `pg_dump` needed).

## Steps

### Stop encrypting to a lost or retired YubiKey

1. Settings → Secret recipients → **Archive** on the key, or
   `DELETE /api/secret-recipients/{id}`. New `POST …/secrets` naming it
   get `422 unit_secret.recipients`.
2. If fewer than two recipients remain active, the page shows a warning
   and every new secret is refused until a second key is registered (Add a
   recipient; the `age1yubikey1…` line from `age-plugin-yubikey --list`).
3. Rotation is `sm-unit rewrap` on the owner's machine ([unit-secrets](unit-secrets.md#lose-a-yubikey)):
   each current secret gets a new version to the current recipient set;
   the old version is superseded, not deleted.

### Who fetched a unit's key

```sql
SELECT created_at, user_id, comment, target_ids
  FROM audit_log
 WHERE action = 'unit_secret.fetched'
   AND '<unit-uuid>' = ANY(target_ids)
 ORDER BY created_at DESC;
```

Every ciphertext response writes exactly one row. Reads write no unit
event, so `GET /api/units/{id}/events` is not the place to look.

### Secrets still readable by an archived key

```sql
SELECT s.unit_id, s.kind, s.label, s.created_at
  FROM unit_secrets s
  JOIN unit_secret_recipients l ON l.secret_id = s.id
  JOIN secret_recipients r ON r.id = l.recipient_id
 WHERE s.superseded_at IS NULL AND r.archived_at IS NOT NULL;
```

A non-empty answer means `sm-unit rewrap` has not finished.

## Verification

- `GET /api/secret-recipients` lists ≥ 2 active recipients.
- The "readable by an archived key" query returns no rows.
- `grep -rnE "import (pyrage|age)\b|from (pyrage|age) |AGE-SECRET-KEY" backend/app` prints nothing: no age library, no identity.

## Rollback

- A recipient archived by mistake: re-add the same `age1…` string (a new
  recipient row; the archived one stays archived). Existing secrets are
  unaffected either way.
- A wrong secret stored: store the right one with the same kind and label;
  the wrong version is superseded. The server offers no delete for secret
  versions — a hard delete of the unit is the only path that removes them.

## Post-mortem prompts

- Did any `unit_secret.fetched` row come from a user or token you did not expect?
- Was a recipient archived before or after the rewrap finished?
- What edit would have helped?
