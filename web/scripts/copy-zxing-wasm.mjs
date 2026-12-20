// Copies the zxing-wasm reader and writer wasm out of node_modules into public/zxing/ so
// Vite serves it from our own origin. Without this, zxing-wasm's default
// `locateFile` pulls the wasm from jsDelivr at runtime — fine for demos,
// not fine for a self-hosted app that must work without third-party CDNs.
//
// Run as `prebuild`. Idempotent.
import { mkdirSync, copyFileSync } from "node:fs";

// The writer draws the on-screen test codes of the scanner test page
// (`src/components/scanner/TestCode.tsx`); it is fetched only there.
const FILES = ["reader/zxing_reader.wasm", "writer/zxing_writer.wasm"];
const DST_DIR = "public/zxing";

mkdirSync(DST_DIR, { recursive: true });
for (const file of FILES) {
  const src = `node_modules/zxing-wasm/dist/${file}`;
  const dst = `${DST_DIR}/${file.split("/")[1]}`;
  copyFileSync(src, dst);
  console.log(`copied ${src} → ${dst}`);
}
