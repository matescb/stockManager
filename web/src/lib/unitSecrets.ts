/**
 * Unit secrets (ADR-0038): types and the `sm-unit` command builder.
 *
 * The browser never sees ciphertext. It lists metadata from
 * `GET /units/{id}/secrets` and shows the command that fetches and
 * decrypts on the owner's machine with a YubiKey. There is deliberately
 * no helper here for the `/ciphertext` route.
 */

export const MIN_SECRET_RECIPIENTS = 2;

export type SecretRecipient = {
  id: string;
  name: string;
  age_recipient: string;
  added_by: string | null;
  created_at: string | null;
  archived_at: string | null;
};

export type UnitSecretRecipientRef = {
  id: string;
  name: string;
  age_recipient: string;
  archived: boolean;
};

export type UnitSecretMeta = {
  id: string;
  unit_id: string;
  kind: string;
  label: string;
  created_at: string | null;
  created_by: string | null;
  superseded_at: string | null;
  superseded_by_id: string | null;
  current: boolean;
  recipients: UnitSecretRecipientRef[];
};

export const SECRET_KIND_LABELS: Record<string, string> = {
  mcu_key: "MCU key",
  readout_key: "Readout-protection key",
  bootloader_key: "Bootloader key",
  sim_pin: "SIM PIN",
  sim_puk: "SIM PUK",
  other: "Other",
};

/** POSIX single-quote a shell word unless it is plainly safe. */
export function shellQuote(word: string): string {
  if (/^[A-Za-z0-9_.:/@%+=-]+$/.test(word)) return word;
  return `'${word.replace(/'/g, `'"'"'`)}'`;
}

/**
 * The exact `sm-unit` invocation that decrypts this secret version.
 *
 * A current version is picked by kind + label (stable across rewraps);
 * a superseded one only by its id.
 */
export function decryptCommand(code: string, secret: UnitSecretMeta): string {
  const base = `sm-unit secret get ${shellQuote(code)} --kind ${shellQuote(secret.kind)}`;
  if (!secret.current) return `${base} --id ${shellQuote(secret.id)}`;
  return `${base} --label ${shellQuote(secret.label)}`;
}

export function activeRecipients(rows: SecretRecipient[]): SecretRecipient[] {
  return rows.filter((r) => !r.archived_at);
}
