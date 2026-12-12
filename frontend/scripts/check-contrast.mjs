// Checks every colour pair listed in lib/tokens.json against WCAG 2.2 AA.
// Run: npm run check:contrast   (exits 1 if any pair fails)
import { readFileSync } from "node:fs";

const tokens = JSON.parse(readFileSync(new URL("../lib/tokens.json", import.meta.url), "utf8"));
const MIN = { text: 4.5, large: 3, graphic: 3 };

function luminance(hex) {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const lin = (c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

function ratio(a, b) {
  const [lo, hi] = [luminance(a), luminance(b)].sort((x, y) => x - y);
  return (hi + 0.05) / (lo + 0.05);
}

let failed = 0;
for (const [kind, pairs] of Object.entries(tokens.contrast)) {
  if (kind.startsWith("$")) continue;
  for (const [fg, bg] of pairs) {
    const a = tokens.color[fg];
    const b = tokens.color[bg];
    if (!a || !b) {
      console.error(`unknown token in pair ${fg} / ${bg}`);
      failed++;
      continue;
    }
    const r = ratio(a, b);
    const ok = r >= MIN[kind];
    if (!ok) failed++;
    console.log(`${ok ? "ok  " : "FAIL"} ${kind.padEnd(7)} ${fg.padEnd(16)} on ${bg.padEnd(12)} ${r.toFixed(2)}:1 (min ${MIN[kind]})`);
  }
}
if (failed) {
  console.error(`\n${failed} pair(s) below WCAG AA`);
  process.exit(1);
}
