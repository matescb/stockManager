/** Pieces shared by the bag and the unit views of a blank sticker. */
import { useEffect, useState } from "react";
import { Tag } from "lucide-react";

export const SEARCH_DEBOUNCE_MS = 250;

export function useDebounced(value: string, ms: number): string {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return debounced;
}

export function StickerHeader({ code }: { code: string }) {
  return (
    <div className="flex items-start gap-3">
      <Tag size={18} className="text-accent shrink-0 mt-0.5" />
      <div>
        <h1 className="page-title">Assign this sticker</h1>
        <p className="text-sm text-muted mt-1">
          Sticker <span className="font-mono">{code}</span> is blank — nothing is
          recorded for it yet.
        </p>
      </div>
    </div>
  );
}
