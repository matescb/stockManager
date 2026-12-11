/**
 * Placeholder panels for unit tabs whose real panel ships separately.
 * Registered in `tabs.tsx`; replace the entry there, then delete the
 * matching export here.
 */
function Placeholder({ title, body }: { title: string; body: string }) {
  return (
    <div className="card p-4 max-w-2xl" data-testid="unit-tab-placeholder">
      <h2 className="card-title">{title}</h2>
      <p className="text-sm text-muted mt-1">{body}</p>
    </div>
  );
}

export function SecretsPlaceholder() {
  return (
    <Placeholder
      title="Secrets"
      body="MCU keys for this unit, stored only as ciphertext encrypted to the owner's YubiKeys. This panel is not available in this build yet."
    />
  );
}

export function AbclPlaceholder() {
  return (
    <Placeholder
      title="As-built configuration"
      body="The as-built configuration list (what is inside this unit, at which firmware and revision). This panel is not available in this build yet."
    />
  );
}
