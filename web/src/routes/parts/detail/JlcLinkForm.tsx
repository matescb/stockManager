import { FormEvent, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import { useWsKey } from "@/lib/queryKeys";
import type { ProviderLink } from "@/types";

type WorkspaceCredentials = {
  provider_credentials?: { provider: string; has_api_key: boolean }[];
};

interface JlcLinkFormProps {
  partId: string;
  link: ProviderLink | undefined;
  onLinked: () => void;
}

const CODE_RE = /^C[1-9][0-9]{0,11}$/;

/**
 * Link a part to JLCPCB by its C-number.
 *
 * JLC cannot be searched by MPN, so unlike DigiKey and Mouser there is no
 * lookup that finds the part: a person (or the matching job) says which
 * JLC part it is, and the refresh then reads JLC's live assembly stock
 * and price for that number. Shown only when the workspace has JLC keys.
 */
export function JlcLinkForm({ partId, link, onLinked }: JlcLinkFormProps) {
  // Same key as Settings → Workspace, so the cache is shared.
  const { data: ws } = useQuery({
    queryKey: useWsKey("ws", "current"),
    queryFn: ({ signal }) => api.get<WorkspaceCredentials>("/workspaces/current", { signal }),
  });
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);

  const configured = (ws?.provider_credentials ?? []).some(
    c => c.provider === "jlcpcb" && c.has_api_key,
  );
  if (!configured) return null;

  const normalized = code.trim().toUpperCase();
  const valid = CODE_RE.test(normalized);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!valid) return;
    setBusy(true);
    try {
      const result = await api.post<{ found: boolean; message?: string }>(
        `/parts/${partId}/refresh-from-provider?provider=jlcpcb&external_id=${encodeURIComponent(normalized)}`,
      );
      if (result.found) {
        toast.success(`Linked to JLCPCB ${normalized}.`);
        setCode("");
        onLinked();
      } else {
        toast.error(result.message ?? `JLCPCB does not list ${normalized}.`);
      }
    } catch (err) {
      toast.error(err instanceof ApiError ? err.userMessage : "Link failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="card p-4 space-y-2">
      <h3 className="card-title">JLCPCB</h3>
      <div className="text-xs text-muted">
        {link?.external_id
          ? `Linked as ${link.external_id}. Enter another C-number to re-link.`
          : "Not linked. JLC cannot be searched by MPN: enter the part's JLC C-number."}{" "}
        Stock shown is JLC&apos;s assembly stock, not LCSC&apos;s and not yours.
      </div>
      <div className="flex gap-2 items-center">
        <input
          className="input w-40 font-mono text-xs"
          aria-label="JLC C-number"
          placeholder="C1525"
          value={code}
          onChange={e => setCode(e.target.value)}
        />
        <button className="btn-primary" type="submit" disabled={busy || !valid}>
          {link ? "Re-link" : "Link"}
        </button>
      </div>
    </form>
  );
}
