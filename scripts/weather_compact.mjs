// Writes weather-v2.json: the same weather as weather.json in a fraction of the download (the app's first visit fetches it).
//
// Lossless:
//  - Every number series is stored as whole numbers (value × scale) and only the change from the step before
//    (air temperature 21.4, 21.3, 21.3 becomes [10, 214, -1, 0]). A null stays null; the next number continues
//    from the last non-null one.
//  - Weather symbols ("clearsky_day", ...) are written once in a list; the series hold their positions.
//  - Each distinct time axis is written once; cells point to it.
// Decoding gives back exactly weather.json's cells (checked below before anything is written).
//
// Format: { v: 2, updated, source, cell, times: [[...]], symbols: [...],
//           cells: { "lat,lon": { time: axisIndex, <number key>: [scale, d0, d1, ...], s1|s6: [symbolIndex|null, ...] } } }
// Decoder: web/src/lib/providers/weatherV2.ts.
//
// Usage: node scripts/weather_compact.mjs site/weather.json site/weather-v2.json
import { readFileSync, writeFileSync } from "node:fs";

const [src, dst] = process.argv.slice(2);
if (!src || !dst) {
  console.error("usage: node scripts/weather_compact.mjs <weather.json> <weather-v2.json>");
  process.exit(2);
}

const file = JSON.parse(readFileSync(src, "utf8"));
if (!file.cells || !file.updated) throw new Error("not a weather.json");

const SYMBOL_KEYS = new Set(["s1", "s6"]);

function scaleFor(values) {
  for (const s of [1, 10, 100, 1000, 10000]) if (values.every((v) => v == null || Math.round(v * s) / s === v)) return s;
  return null;
}

function encodeNumbers(values) {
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

function decodeNumbers([s, ...d]) {
  let p = 0;
  return d.map((x) => (x == null ? null : ((p += x), p / s)));
}

const times = [];
const timeIndex = new Map();
const symbols = [];
const symbolIndex = new Map();
const sym = (v) => {
  if (v == null) return null;
  if (!symbolIndex.has(v)) {
    symbolIndex.set(v, symbols.length);
    symbols.push(v);
  }
  return symbolIndex.get(v);
};

const cells = {};
for (const [key, col] of Object.entries(file.cells)) {
  const tKey = JSON.stringify(col.time);
  if (!timeIndex.has(tKey)) {
    timeIndex.set(tKey, times.length);
    times.push(col.time);
  }
  const out = { time: timeIndex.get(tKey) };
  for (const [k, series] of Object.entries(col)) {
    if (k === "time") continue;
    if (SYMBOL_KEYS.has(k)) out[k] = series.map(sym);
    else if (series.every((v) => v == null || typeof v === "number")) out[k] = encodeNumbers(series);
    else throw new Error(`unexpected column ${k}`);
  }
  cells[key] = out;
}

// Never publish a file that decodes to anything but the original.
for (const [key, col] of Object.entries(file.cells)) {
  const enc = cells[key];
  const back = {};
  for (const k of Object.keys(col)) {
    if (k === "time") back.time = times[enc.time];
    else if (SYMBOL_KEYS.has(k)) back[k] = enc[k].map((i) => (i == null ? null : symbols[i]));
    else back[k] = decodeNumbers(enc[k]);
  }
  if (JSON.stringify(back) !== JSON.stringify(col)) throw new Error(`round trip differs for ${key}`);
}

const out = JSON.stringify({ v: 2, updated: file.updated, source: file.source, cell: file.cell, times, symbols, cells });
writeFileSync(dst, out);
console.log(`wrote ${dst}: ${Object.keys(cells).length} cells, ${times.length} time axes, ${symbols.length} symbols, ${out.length} bytes (weather.json: ${JSON.stringify(file).length})`);
