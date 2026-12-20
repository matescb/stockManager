import { useEffect, useState } from "react";

type Props = {
  /** What the code encodes. */
  text: string;
  format: "DataMatrix" | "QRCode" | "Code128";
  /** Accessible name; the code itself means nothing to a screen reader. */
  label: string;
};

/**
 * A code drawn on screen for the scanner to read (the scanner test page):
 * a 2D test code, or a Code 128 that carries a scanner setting. Drawn by the zxing-wasm writer the camera decoder already ships
 * with; the writer's wasm is served from our own origin
 * (`scripts/copy-zxing-wasm.mjs`) and fetched only when this renders.
 */
export default function TestCode({ text, format, label }: Props) {
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setSrc(null);
    setFailed(false);
    (async () => {
      try {
        const { prepareZXingModule, writeBarcode } = await import("zxing-wasm/writer");
        await prepareZXingModule({
          overrides: {
            locateFile: (path: string) => (path.endsWith(".wasm") ? "/zxing/zxing_writer.wasm" : path),
          },
          fireImmediately: true,
        });
        const result = await writeBarcode(text, { format, withQuietZones: true });
        if (cancelled) return;
        if (result.error || !result.svg) throw new Error(result.error || "no image");
        // As an image, not as markup: nothing in the SVG can run.
        setSrc(`data:image/svg+xml;charset=utf-8,${encodeURIComponent(result.svg)}`);
      } catch {
        if (!cancelled) setFailed(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [text, format]);

  if (failed) return <div className="text-xs text-muted">Could not draw this test code.</div>;
  const size = format === "Code128" ? "h-24 w-80 max-w-full object-contain" : "h-40 w-40";
  if (!src) return <div className={`${size} rounded bg-panel2 animate-pulse`} aria-hidden="true" />;
  // White backing and padding: a scanner needs the quiet zone, in dark mode too.
  return <img src={src} alt={label} className={`${size} rounded bg-white p-2 [image-rendering:pixelated]`} />;
}
