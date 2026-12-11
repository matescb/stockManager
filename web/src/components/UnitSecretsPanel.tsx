import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useWsKey } from "@/lib/queryKeys";
import { InlineQueryError } from "@/components/QueryStateBoundary";
import {
  activeRecipients,
  decryptCommand,
  MIN_SECRET_RECIPIENTS,
  SECRET_KIND_LABELS,
  type SecretRecipient,
  type UnitSecretMeta,
} from "@/lib/unitSecrets";

function formatWhen(value: string | null): string {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? "—" : parsed.toLocaleString();
}

async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast.success("Command copied.");
  } catch {
    toast.error("Couldn't copy — select the command and copy it manually.");
  }
}

function SecretRow({ code, secret }: { code: string; secret: UnitSecretMeta }) {
  const command = decryptCommand(code, secret);
  return (
    <tr className={secret.current ? "" : "opacity-60"}>
      <td>
        <span className="font-medium">{SECRET_KIND_LABELS[secret.kind] ?? secret.kind}</span>
        {secret.label && <span className="text-muted ml-1">· {secret.label}</span>}
        {!secret.current && <span className="pill ml-2 text-xs">Superseded</span>}
      </td>
      <td className="text-xs">
        {secret.recipients.map((r) => (
          <span key={r.id} className={r.archived ? "pill mr-1 line-through" : "pill mr-1"}>
            {r.name}
          </span>
        ))}
      </td>
      <td className="text-xs whitespace-nowrap">{formatWhen(secret.created_at)}</td>
      <td>
        <div className="flex items-center gap-2">
          <code className="font-mono text-xs break-all rounded bg-panel2 p-1">{command}</code>
          <button type="button" className="btn btn-sm" onClick={() => copy(command)}>
            Copy
          </button>
        </div>
      </td>
    </tr>
  );
}

/**
 * Secrets panel for a unit page (ADR-0038).
 *
 * Metadata only: kinds, labels, recipients and supersede history. The
 * browser never fetches ciphertext — each row shows the `sm-unit` command
 * that downloads and decrypts it on a machine with a YubiKey.
 */
export default function UnitSecretsPanel({ unitId, code }: { unitId: string; code: string }) {
  const [showHistory, setShowHistory] = useState(false);
  const secretsQuery = useQuery({
    queryKey: useWsKey("units", unitId, "secrets"),
    queryFn: ({ signal }) => api.get<UnitSecretMeta[]>(`/units/${unitId}/secrets`, { signal }),
  });
  const recipientsQuery = useQuery({
    queryKey: useWsKey("secret-recipients", { archived: false }),
    queryFn: ({ signal }) => api.get<SecretRecipient[]>("/secret-recipients", { signal }),
  });
  const secrets = secretsQuery.data ?? [];
  const current = secrets.filter((s) => s.current);
  const superseded = secrets.filter((s) => !s.current);
  const active = activeRecipients(recipientsQuery.data ?? []);
  const shown = showHistory ? [...current, ...superseded] : current;

  return (
    <div className="card p-4 space-y-3">
      <h2 className="card-title">Secrets</h2>
      <p className="text-xs text-muted">
        Encrypted with age to the workspace&apos;s YubiKeys; this server cannot read them.
        Store one with <code>sm-unit secret put {code} --kind mcu_key …</code>.
      </p>
      <InlineQueryError query={secretsQuery} label="Secrets" />
      {recipientsQuery.isSuccess && active.length < MIN_SECRET_RECIPIENTS && (
        <div className="text-sm text-warning" role="alert">
          Only {active.length} active recipient{active.length === 1 ? "" : "s"} —{" "}
          <Link to="/settings/secret-recipients" className="underline">
            register a second YubiKey
          </Link>{" "}
          before storing secrets.
        </div>
      )}
      {secretsQuery.isLoading ? (
        <div className="text-muted text-sm">Loading…</div>
      ) : secrets.length === 0 ? (
        <div className="text-muted text-sm">No secrets stored for this unit.</div>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Secret</th>
              <th>Recipients</th>
              <th>Stored</th>
              <th>Decrypt with</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((s) => (
              <SecretRow key={s.id} code={code} secret={s} />
            ))}
          </tbody>
        </table>
      )}
      {superseded.length > 0 && (
        <button type="button" className="btn btn-sm" onClick={() => setShowHistory((v) => !v)}>
          {showHistory ? "Hide" : "Show"} superseded versions ({superseded.length})
        </button>
      )}
    </div>
  );
}
