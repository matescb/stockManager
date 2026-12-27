import { FormEvent, useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import {
  type CredentialField,
  PROVIDERS,
  providerCredentialFields,
  providerLabel,
  providerNote,
} from "@/lib/providers";
import { wsKeyOf } from "@/lib/queryKeys";

export type ProviderCredential = {
  provider: string;
  has_api_key: boolean;
  has_api_secret: boolean;
  /** JLCPCB's third value (its secret key); absent on older responses. */
  has_api_extra?: boolean;
};

type Slot = CredentialField["slot"];

export type ProvidersWorkspace = {
  parts_provider: string;
  provider_credentials: ProviderCredential[];
};

type CredentialsBody = { provider: string } & Partial<Record<Slot, string>>;

type CredentialsResponse = {
  provider: string;
  has_api_key: boolean;
  has_api_secret: boolean;
  has_api_extra?: boolean;
  provider_credentials: ProviderCredential[];
};

interface ProvidersCardProps {
  workspace: ProvidersWorkspace;
  workspaceId: string | null | undefined;
}

/**
 * Additional (secondary) parts providers.
 *
 * The workspace's PRIMARY provider is configured on the card above and
 * owns the part's own manufacturer / MPN / description. Anything set
 * here is a second catalog source: it contributes price and stock data
 * under its own namespace and never rewrites a part's fields. Only
 * providers that aren't already the primary are listed.
 */
export function ProvidersCard({ workspace, workspaceId }: ProvidersCardProps) {
  const secondaries = PROVIDERS.filter(p => p.name !== workspace.parts_provider);

  if (secondaries.length === 0) return null;

  return (
    <div className="card p-4 mb-4 space-y-4 text-sm">
      <div>
        <h2 className="card-title">Additional providers</h2>
        <div className="text-xs text-muted">
          A second catalog source for price and availability. Its data lands
          on a part&apos;s Sourcing tab under that provider&apos;s own name and
          never overwrites the part&apos;s manufacturer or description.
        </div>
      </div>
      {secondaries.map(provider => (
        <ProviderRow
          key={provider.name}
          provider={provider.name}
          credential={workspace.provider_credentials.find(
            c => c.provider === provider.name,
          )}
          workspaceId={workspaceId}
        />
      ))}
    </div>
  );
}

interface ProviderRowProps {
  provider: string;
  credential: ProviderCredential | undefined;
  workspaceId: string | null | undefined;
}

type Presence = Record<Slot, boolean>;

function presenceOf(c: ProviderCredential | CredentialsResponse | undefined): Presence {
  return {
    api_key: Boolean(c?.has_api_key),
    api_secret: Boolean(c?.has_api_secret),
    api_extra: Boolean(c?.has_api_extra),
  };
}

const EMPTY: Record<Slot, string> = { api_key: "", api_secret: "", api_extra: "" };

function ProviderRow({ provider, credential, workspaceId }: ProviderRowProps) {
  const qc = useQueryClient();
  const label = providerLabel(provider);
  const fields = providerCredentialFields(provider);
  const note = providerNote(provider);

  const [values, setValues] = useState<Record<Slot, string>>(EMPTY);
  const [touched, setTouched] = useState<Set<Slot>>(new Set());
  const [present, setPresent] = useState<Presence>(presenceOf(credential));

  // Resync when the workspace query refetches — the same pattern as
  // SourcingCard, so a save elsewhere doesn't leave stale pills here.
  useEffect(() => {
    setValues(EMPTY);
    setTouched(new Set());
    setPresent(presenceOf(credential));
  }, [credential]);

  const saveMutation = useMutation({
    mutationKey: ["workspace", "provider-credentials", provider],
    mutationFn: (body: CredentialsBody) =>
      api.put<CredentialsResponse, CredentialsBody>(
        "/workspaces/current/provider-credentials",
        body,
      ),
    onSuccess: (saved) => {
      qc.invalidateQueries({ queryKey: wsKeyOf(workspaceId, "ws", "current") });
      setValues(EMPTY);
      setTouched(new Set());
      const now = presenceOf(saved);
      setPresent(now);
      toast.success(
        Object.values(now).some(Boolean)
          ? `${label} credentials saved.`
          : `${label} credentials cleared.`,
      );
    },
    onError: (e) => {
      toast.error(e instanceof ApiError ? e.userMessage : "Failed");
    },
  });

  const configured = fields.every(f => present[f.slot]);
  const anyStored = fields.some(f => present[f.slot]);
  const busy = saveMutation.isPending;

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    // The server rejects a body with no credential field; don't send one.
    if (touched.size === 0) return;
    const body: CredentialsBody = { provider };
    for (const slot of touched) body[slot] = values[slot];
    saveMutation.mutate(body);
  }

  function clearAll() {
    // Both legacy slots always, as before; the third only where the
    // provider has one (the server refuses `api_extra` for the others).
    const body: CredentialsBody = { provider, api_key: "", api_secret: "" };
    if (fields.some(f => f.slot === "api_extra")) body.api_extra = "";
    saveMutation.mutate(body);
  }

  return (
    <form onSubmit={submit} className="space-y-2 border-t border-border pt-3 first:border-0 first:pt-0">
      <div className="flex items-center justify-between gap-3">
        <h3 className="font-medium">{label}</h3>
        {configured && (
          <span
            className="pill bg-success/10 text-success"
            aria-label={`${label} credentials configured`}
          >
            Configured ✓
          </span>
        )}
      </div>
      {note && <div className="text-xs text-muted">{note}</div>}
      <div className="flex flex-wrap gap-2 items-center">
        {fields.map(f => (
          <input
            key={f.slot}
            className="input flex-1 min-w-[12rem] font-mono text-xs"
            type="password"
            autoComplete="off"
            aria-label={`${label} ${f.label}`}
            value={values[f.slot]}
            onChange={(e) => {
              const value = e.target.value;
              setTouched(prev => new Set(prev).add(f.slot));
              setValues(prev => ({ ...prev, [f.slot]: value }));
            }}
            placeholder={present[f.slot] ? `•••••••• (${f.label} set)` : f.label}
          />
        ))}
        <button
          className="btn-primary"
          type="submit"
          disabled={busy || touched.size === 0}
        >
          Save
        </button>
        {anyStored && (
          <button className="btn" type="button" disabled={busy} onClick={clearAll}>
            Clear
          </button>
        )}
      </div>
    </form>
  );
}
