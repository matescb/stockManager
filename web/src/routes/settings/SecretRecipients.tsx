import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useApiMutation } from "@/lib/mutations";
import { useWsKey, wsKeyOf } from "@/lib/queryKeys";
import { useConfirm } from "@/components/ConfirmDialog";
import { InlineQueryError } from "@/components/QueryStateBoundary";
import {
  activeRecipients,
  MIN_SECRET_RECIPIENTS,
  type SecretRecipient,
} from "@/lib/unitSecrets";

type Member = { user_id: string; role: string };
type CreateBody = { name: string; age_recipient: string };

const ADMIN_ROLES = new Set(["admin", "owner"]);

function formatWhen(value: string | null): string {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? "—" : parsed.toLocaleDateString();
}

/**
 * Settings → Secret recipients: the age public keys (one per YubiKey) that
 * unit secrets are encrypted to. Public keys only — nothing on this page
 * can decrypt anything. Owner/admin add and archive; members read.
 */
export default function SecretRecipientsSettings() {
  const confirm = useConfirm();
  const qc = useQueryClient();
  const { me, workspaceId } = useAuth();
  const [name, setName] = useState("");
  const [recipient, setRecipient] = useState("");
  const [showArchived, setShowArchived] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const membersQuery = useQuery({
    queryKey: useWsKey("ws", "members"),
    queryFn: ({ signal }) => api.get<Member[]>("/workspaces/members", { signal }),
  });
  const isAdmin = useMemo(() => {
    const myId = me?.user?.id;
    const mine = (membersQuery.data ?? []).find((m) => m.user_id === myId);
    return mine ? ADMIN_ROLES.has(mine.role) : false;
  }, [me, membersQuery.data]);

  const recipientsQuery = useQuery({
    queryKey: useWsKey("secret-recipients", { archived: showArchived }),
    queryFn: ({ signal }) =>
      api.get<SecretRecipient[]>(
        `/secret-recipients${showArchived ? "?archived=true" : ""}`,
        { signal },
      ),
  });
  const rows = recipientsQuery.data ?? [];
  const activeCount = activeRecipients(rows).length;

  function invalidate() {
    qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, "secret-recipients") });
  }

  const createMutation = useApiMutation<SecretRecipient, CreateBody>({
    mutationKey: ["secret-recipients", "create"],
    mutationFn: (body) => api.post<SecretRecipient, CreateBody>("/secret-recipients", body),
    onSuccess: () => {
      invalidate();
      setName("");
      setRecipient("");
      toast.success("Recipient added.");
    },
    onError: (e) => {
      const message = e instanceof ApiError ? e.userMessage : "Failed";
      setErr(message);
      toast.error(message);
    },
  });

  const archiveMutation = useApiMutation<unknown, string>({
    mutationKey: ["secret-recipients", "archive"],
    mutationFn: (id) => api.delete(`/secret-recipients/${id}`),
    onSuccess: () => {
      invalidate();
      toast.success("Recipient archived.");
    },
    onError: (e) => toast.error(e instanceof ApiError ? e.userMessage : "Failed"),
  });

  function submit(e: React.FormEvent) {
    e.preventDefault();
    setErr(null);
    if (!name.trim() || !recipient.trim()) {
      setErr("Name and recipient are both required.");
      return;
    }
    if (!recipient.trim().toLowerCase().startsWith("age1")) {
      setErr("The recipient is an age public key starting with age1….");
      return;
    }
    createMutation.mutate({ name: name.trim(), age_recipient: recipient.trim() });
  }

  async function archive(row: SecretRecipient) {
    const ok = await confirm({
      title: `Archive "${row.name}"?`,
      message:
        "New secrets will not be encrypted to this key. Secrets already stored stay encrypted to it until you run `sm-unit rewrap`.",
      severity: "danger",
      confirmLabel: "Archive",
    });
    if (ok) archiveMutation.mutate(row.id);
  }

  return (
    <div className="max-w-4xl">
      <h1 className="page-title mb-4">Secret recipients</h1>
      <p className="text-sm text-muted mb-4">
        Unit secrets (MCU keys, SIM PINs) are encrypted on your machine by{" "}
        <code>sm-unit</code> to every active recipient below — one age public key per
        YubiKey. The server stores only ciphertext and cannot decrypt it.
      </p>

      <InlineQueryError query={recipientsQuery} label="Secret recipients" className="mb-3" />

      {!recipientsQuery.isLoading && !showArchived && activeCount < MIN_SECRET_RECIPIENTS && (
        <div className="card p-4 mb-4 border-warning/50" role="alert">
          <h2 className="card-title">
            {activeCount === 0 ? "No recipients" : "Only one recipient"}
          </h2>
          <p className="text-sm text-muted">
            Storing a secret needs at least {MIN_SECRET_RECIPIENTS} active recipients, so a lost
            YubiKey never locks a key away for good. Register a second YubiKey before
            provisioning units.
          </p>
        </div>
      )}

      <div className="card p-4 space-y-3 mb-4">
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={showArchived}
            onChange={(e) => setShowArchived(e.target.checked)}
          />
          Show archived
        </label>
        {recipientsQuery.isLoading ? (
          <div className="text-muted text-sm">Loading…</div>
        ) : rows.length === 0 ? (
          <div className="text-muted text-sm">
            {showArchived ? "No archived recipients." : "No recipients yet."}
          </div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Recipient</th>
                <th>Added</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.id} className={row.archived_at ? "opacity-50" : ""}>
                  <td className="font-medium">
                    {row.name}
                    {row.archived_at && <span className="pill ml-2 text-xs">Archived</span>}
                  </td>
                  <td>
                    <code className="font-mono text-xs break-all">{row.age_recipient}</code>
                  </td>
                  <td>{formatWhen(row.created_at)}</td>
                  <td className="whitespace-nowrap">
                    {isAdmin && !row.archived_at && (
                      <button
                        type="button"
                        className="btn-danger btn-sm"
                        disabled={archiveMutation.isPending}
                        onClick={() => archive(row)}
                      >
                        Archive
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {isAdmin ? (
        <form onSubmit={submit} className="card p-4 space-y-3" noValidate>
          <h2 className="card-title">Add a recipient</h2>
          {err && <div className="text-danger text-sm">{err}</div>}
          <div>
            <label className="label" htmlFor="recipient-name">Name</label>
            <input
              id="recipient-name"
              className="input"
              maxLength={200}
              placeholder="YubiKey 5C — safe"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div>
            <label className="label" htmlFor="recipient-key">age recipient</label>
            <input
              id="recipient-key"
              className="input font-mono"
              maxLength={500}
              placeholder="age1yubikey1…"
              value={recipient}
              onChange={(e) => setRecipient(e.target.value)}
            />
            <div className="text-xs text-muted mt-1">
              Printed by <code>age-plugin-yubikey --list</code>. Public; safe to paste.
            </div>
          </div>
          <button className="btn-primary" disabled={createMutation.isPending}>
            {createMutation.isPending ? "Adding…" : "Add recipient"}
          </button>
        </form>
      ) : (
        <div className="text-sm text-muted">Only an owner or admin can change recipients.</div>
      )}
    </div>
  );
}
