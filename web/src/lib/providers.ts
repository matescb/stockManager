/**
 * The single frontend registry of parts providers.
 *
 * Everything the UI needs to know about a provider — its display name,
 * whether its credentials are a key/secret pair, where to search it by
 * MPN, and the `"{provider}:"` custom-field namespace it owns — is
 * derived from `PROVIDERS` below. Adding a provider is one entry here
 * plus the backend list; see
 * [ADR-0031](../../../docs/adr/0031-primary-and-secondary-parts-providers.md).
 *
 * Mirrors `backend/app/domain/parts/provider_fields.py::KNOWN_PROVIDER_NAMES`
 * and the `Literal`s in `backend/app/domain/workspaces/schemas.py`.
 */

/** One credential the settings form asks for, and the API field it fills. */
export type CredentialField = {
  slot: "api_key" | "api_secret" | "api_extra";
  label: string;
};

export type ProviderDefinition = {
  name: string;
  label: string;
  /** DigiKey authenticates with client_id + client_secret; Mouser with one key. */
  needsSecret: boolean;
  /**
   * The credentials, in order. Omitted = derived from `needsSecret`
   * (API key, or Client ID + Client Secret).
   */
  credentials?: readonly CredentialField[];
  /**
   * The provider can be asked by MPN. JLCPCB cannot: a part is linked
   * to it by JLC's own C-number (`provider_fields.CODE_KEYED_PROVIDER_NAMES`).
   */
  searchesByMpn?: boolean;
  /** One-line note shown under the provider in Settings. */
  note?: string;
  searchUrl: (mpn: string) => string;
};

export const PROVIDERS: readonly ProviderDefinition[] = [
  {
    name: "mouser",
    label: "Mouser",
    needsSecret: false,
    searchUrl: mpn => `https://www.mouser.com/c/?q=${encodeURIComponent(mpn)}`,
  },
  {
    name: "digikey",
    label: "DigiKey",
    needsSecret: true,
    searchUrl: mpn =>
      `https://www.digikey.com/en/products/result?keywords=${encodeURIComponent(mpn)}`,
  },
  {
    name: "jlcpcb",
    label: "JLCPCB",
    needsSecret: true,
    credentials: [
      { slot: "api_key", label: "App ID" },
      { slot: "api_secret", label: "Access key" },
      { slot: "api_extra", label: "Secret key" },
    ],
    searchesByMpn: false,
    note:
      "JLC assembly stock and price (USD), read only. Parts are linked by " +
      "their JLC C-number, not by MPN. If JLC's IP whitelist is on, the " +
      "server's address must be on it.",
    searchUrl: code =>
      `https://jlcpcb.com/parts/componentSearch?searchTxt=${encodeURIComponent(code)}`,
  },
] as const;

export const KNOWN_PROVIDER_NAMES: readonly string[] = PROVIDERS.map(p => p.name);

const BY_NAME = new Map(PROVIDERS.map(p => [p.name, p]));

/** Display name, falling back to the raw value for anything unrecognised. */
export function providerLabel(name: string | null | undefined): string {
  if (!name) return "";
  return BY_NAME.get(name)?.label ?? name;
}

/** True when this provider needs a second credential (a client secret). */
export function providerNeedsSecret(name: string): boolean {
  return BY_NAME.get(name)?.needsSecret ?? false;
}

/** The credential fields Settings asks for, in order. */
export function providerCredentialFields(name: string): readonly CredentialField[] {
  const def = BY_NAME.get(name);
  if (def?.credentials) return def.credentials;
  return def?.needsSecret
    ? [
        { slot: "api_key", label: "Client ID" },
        { slot: "api_secret", label: "Client Secret" },
      ]
    : [{ slot: "api_key", label: "API key" }];
}

/** False for a provider that knows parts only by its own number (JLCPCB). */
export function providerSearchesByMpn(name: string | null | undefined): boolean {
  if (!name) return true;
  return BY_NAME.get(name)?.searchesByMpn ?? true;
}

/** The provider's one-line Settings note, if any. */
export function providerNote(name: string): string | undefined {
  return BY_NAME.get(name)?.note;
}

/** The provider's own search page for an MPN, or null if we can't build one. */
export function providerSearchUrl(
  name: string | null | undefined,
  mpn: string | null | undefined,
): string | null {
  if (!name || !mpn) return null;
  return BY_NAME.get(name)?.searchUrl(mpn) ?? null;
}
