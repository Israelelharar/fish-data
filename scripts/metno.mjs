// Weather forecast for every beach from MET Norway Locationforecast 2.0 (CC BY 4.0, credit "MET Norway").
// Fetched here once an hour and served to every user as one file, instead of every phone calling MET.
// MET's terms ask exactly for this: an identifying User-Agent, caching, and a server in between at scale.
// https://api.met.no/doc/TermsOfService
// Points: data/wind-points.json (every beach, at the beach). Points in the same 0.02° cell share a request,
// the same rule the app uses, so the app finds its cell by the same key.
// Usage: node scripts/metno.mjs tmp/weather.json [previous-file]
import { readFileSync, writeFileSync } from "node:fs";

const out = process.argv[2] ?? "tmp/weather.json";
const prevFile = process.argv[3];
const API = "https://api.met.no/weatherapi/locationforecast/2.0/complete";
const UA = "dayag-hacham-data/1.0 (+https://github.com/Israelelharar/fish-data)";
const KEEP = ["air_temperature", "wind_speed", "wind_from_direction", "wind_speed_of_gust", "air_pressure_at_sea_level", "cloud_area_fraction"];

// The previous run's file is reused when it is younger than 40 minutes (the schedule fires twice an hour).
if (prevFile) {
  try {
    const prev = JSON.parse(readFileSync(prevFile, "utf8"));
    if (Date.now() - Date.parse(prev.updated) < 40 * 60_000) {
      console.log(`weather.json is ${Math.round((Date.now() - Date.parse(prev.updated)) / 60_000)} min old: kept`);
      writeFileSync(out, JSON.stringify(prev));
      process.exit(0);
    }
  } catch { /* no previous file */ }
}

const cell = (x) => (Math.round(x / 0.02) * 0.02).toFixed(2);
const points = JSON.parse(readFileSync(new URL("../data/wind-points.json", import.meta.url), "utf8"));
const cells = [...new Map(points.map((p) => [`${cell(p.lat)},${cell(p.lon)}`, p])).entries()];

async function one(lat, lon) {
  for (let attempt = 1; attempt <= 3; attempt++) {
    try {
      const res = await fetch(`${API}?lat=${lat.toFixed(4)}&lon=${lon.toFixed(4)}`, {
        headers: { "User-Agent": UA, Accept: "application/json" }, signal: AbortSignal.timeout(30_000),
      });
      if (res.status === 429 || res.status >= 500) throw new Error(`MET ${res.status}`);
      if (!res.ok) throw new Error(`MET ${res.status} (not retried)`);
      return (await res.json()).properties.timeseries;
    } catch (e) {
      if (attempt === 3 || String(e.message).includes("not retried")) throw e;
      await new Promise((r) => setTimeout(r, 3000 * attempt));
    }
  }
}

/** Columnar and trimmed: only what the app reads (about a third of MET's size). */
function compact(ts) {
  const c = { time: [], r1: [], s1: [], r6: [], s6: [] };
  for (const k of KEEP) c[k] = [];
  for (const s of ts) {
    c.time.push(s.time);
    for (const k of KEEP) c[k].push(s.data.instant.details[k] ?? null);
    c.r1.push(s.data.next_1_hours?.details?.precipitation_amount ?? null);
    c.s1.push(s.data.next_1_hours?.summary?.symbol_code ?? null);
    c.r6.push(s.data.next_6_hours?.details?.precipitation_amount ?? null);
    c.s6.push(s.data.next_6_hours?.summary?.symbol_code ?? null);
  }
  return c;
}

const result = {};
let failed = 0;
const queue = [...cells];
async function worker() {
  for (let item = queue.shift(); item; item = queue.shift()) {
    const [key, p] = item;
    try {
      result[key] = compact(await one(p.lat, p.lon));
    } catch (e) {
      failed++;
      console.error(`${key}: ${e.message}`);
    }
    await new Promise((r) => setTimeout(r, 150)); // well under MET's 20 requests per second
  }
}
await Promise.all([worker(), worker(), worker()]);

// Fail the step (keeping the last good file) if most cells are missing.
if (failed > cells.length / 4) {
  console.error(`too many failures: ${failed} of ${cells.length}`);
  process.exit(1);
}
writeFileSync(out, JSON.stringify({ updated: new Date().toISOString(), source: "MET Norway (CC BY 4.0)", cell: 0.02, cells: result }));
console.log(`weather: ${Object.keys(result).length} of ${cells.length} cells, ${failed} failed`);
