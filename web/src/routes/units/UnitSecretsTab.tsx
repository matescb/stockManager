/**
 * The unit page's Secrets tab: metadata of the unit's age-encrypted
 * secrets and the `sm-unit` command that decrypts each one on the owner's
 * machine. The server holds ciphertext only (ADR-0038 secrets addendum);
 * this tab never fetches it.
 */
import UnitSecretsPanel from "@/components/UnitSecretsPanel";
import { useUnitContext } from "./context";

export default function UnitSecretsTab() {
  const { unit } = useUnitContext();
  if (!unit.code) {
    return (
      <div className="card p-4 max-w-2xl text-sm text-muted">
        This unit has no code yet, so its secrets cannot be addressed by the
        <code className="mx-1">sm-unit</code>CLI.
      </div>
    );
  }
  return <UnitSecretsPanel unitId={unit.id} code={unit.code} />;
}
