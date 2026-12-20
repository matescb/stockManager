import { useEffect, useRef, type MutableRefObject } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { heldFromState } from "./heldScans";
import { classifyScan, type ScanSource, type ScannedBag } from "./scanCode";

type Options = {
  onBag: (bag: ScannedBag) => void;
  onSticker: (code: string, source: ScanSource) => void;
  /** True while the held bags are being added: each is its own bag, never
   *  the answer to a question a previous one raised. */
  replaying: MutableRefObject<boolean>;
};

/** Add the bags the Receive page was holding when this box was scanned. */
export function useHeldReplay({ onBag, onSticker, replaying }: Options): void {
  const location = useLocation();
  const navigate = useNavigate();
  const handled = useRef<unknown>(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    const state: unknown = location.state;
    const held = heldFromState(state);
    // Once per hand-over: an effect that runs twice (StrictMode) sees the
    // same state object the second time.
    if (held.length === 0 || handled.current === state) return;
    handled.current = state;
    // Dropped from the history entry first, so a reload or the Back button
    // does not add the same bags again.
    navigate(`${location.pathname}${location.search}`, { replace: true, state: null });
    void (async () => {
      replaying.current = true;
      try {
        for (const item of held) {
          // The page was left mid-way: nothing more is saved behind its back.
          if (!mounted.current) return;
          if (item.kind === "sticker") {
            onSticker(item.code, "wedge");
            continue;
          }
          const scanned = await classifyScan(item.raw, "wedge");
          if (!mounted.current) return;
          if (scanned.kind === "bag") onBag(scanned);
          else toast.error(`Could not read ${item.label} again — scan that bag once more`);
        }
      } finally {
        replaying.current = false;
      }
    })();
  }, [location, navigate, onBag, onSticker, replaying]);
}
