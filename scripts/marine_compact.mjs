// Writes marine-v2.json: the same sea data as marine.json in about a third of the download.
// The app downloads it on every first visit, so its size is felt directly (marine.json is ~1.8 MB, ~190 KB sent).
//
// Lossless, two steps:
//  1. Beaches that read the same sea cell (most of them: 141 beaches, ~45 cells) share one copy.
//  2. Each hourly series is stored as whole numbers (value × scale) and only the change from the hour before.
//     Sea temperature 22.51, 22.50, 22.50 becomes [100, 2251, -1, 0]: long runs of small numbers compress very well.
// Decoding gives back exactly the numbers in marine.json (checked below before anything is written).
//
// Format: { v: 2, generatedAt, source, t: [...hours], cells: [{ key: [scale, d0, d1, ...] }], points: { beachId: cellIndex } }
// A null stays null; the next number continues from the last non-null one. Decoder: web/src/lib/providers/marineV2.ts.
//
// Usage: node scripts/marine_compact.mjs site/marine.json site/marine-v2.json
import { readFileSync, writeFileSync } from "node:fs";

const [src, dst] = process.argv.slice(2);
if (!src || !dst) {
  console.error("usage: node scripts/marine_compact.mjs <marine.json> <marine-v2.json>");
  process.exit(2);
}

const file = JSON.parse(readFileSync(src, "utf8"));
if (!file.t || !file.points) throw new Error("marine.json without a shared time axis: nothing to compact");

/** Smallest power of ten that turns every value of the series into an exact whole number. */
function scaleFor(values) {
  for (const s of [1, 10, 100, 1000, 10000]) if (values.every((v) => v == null || Math.round(v * s) / s === v)) return s;
  return null;
}

function encodeSeries(values) {
  const s = scaleFor(values);
  if (s == null) throw new Error("a series has more than 4 decimals");
  let prev = 0;
  const out = [s];
  for (const v of values) {
    if (v == null) {
      out.push(null);
      continue;
    }
    const n = Math.round(v * s);
    out.push(n - prev);
    prev = n;
  }
  return out;
}

function decodeSeries([s, ...d]) {
  let p = 0;
  return d.map((x) => (x == null ? null : ((p += x), p / s)));
}

const cells = [];
const byContent = new Map();
const points = {};
for (const [id, entry] of Object.entries(file.points)) {
  const key = JSON.stringify(entry);
  let i = byContent.get(key);
  if (i === undefined) {
    const cell = {};
    for (const [k, series] of Object.entries(entry)) cell[k] = encodeSeries(series);
    i = cells.length;
    cells.push(cell);
    byContent.set(key, i);
  }
  points[id] = i;
}

// Never publish a file that decodes to anything but the original.
for (const [id, entry] of Object.entries(file.points)) {
  const cell = cells[points[id]];
  const back = Object.fromEntries(Object.entries(cell).map(([k, enc]) => [k, decodeSeries(enc)]));
  if (JSON.stringify(back) !== JSON.stringify(entry)) throw new Error(`round trip differs for ${id}`);
}

const out = JSON.stringify({ v: 2, generatedAt: file.generatedAt, source: file.source, t: file.t, cells, points });
writeFileSync(dst, out);
console.log(`wrote ${dst}: ${Object.keys(points).length} beaches in ${cells.length} cells, ${out.length} bytes (marine.json: ${JSON.stringify(file).length})`);
