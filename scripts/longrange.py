"""
Builds longrange.json: a rough outlook for days 7-15 for every beach, every 6 hours.

  SOURCE  ECMWF IFS open data (0.25 deg, runs 00/12 UTC reach 360 h). Licence CC BY 4.0, credit "ECMWF".
          Atmosphere: 10u/10v (wind), 10fg (gust), 2t (temperature), tp (rain).  Waves: swh, mwp, mwd.

The app shows its own detailed forecast for the first week; this file only extends it, so it starts
at 144 h. ECMWF files are global (no area cut-out), so this runs only when a newer run exists
(about twice a day); otherwise the last good file stays live.

Run:  python scripts/longrange.py site/longrange.json [previous longrange.json URL]
"""
import json
import math
import shutil
import sys
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import eccodes

ROOT = Path(__file__).resolve().parent.parent
STEPS = list(range(144, 361, 6))
ATMOS = ["10u", "10v", "10fg", "2t", "tp"]
WAVE = ["swh", "mwp", "mwd"]
SOURCES = ("ecmwf", "aws", "azure", "google")


def log(*a):
    print(*a, flush=True)


def load(name):
    return json.loads((ROOT / "data" / name).read_text(encoding="utf8"))


def messages(path: Path):
    data = path.read_bytes()
    pos = 0
    while (start := data.find(b"GRIB", pos)) != -1:
        length = int.from_bytes(data[start + 8:start + 16], "big")
        yield data[start:start + length]
        pos = start + length


class Grid:
    """Nearest (valid) grid cell per point, computed once per grid geometry."""

    def __init__(self):
        self.cache = {}

    def index(self, gid, values, missing, pts, need_valid):
        keys = ("Ni", "Nj", "latitudeOfFirstGridPointInDegrees", "longitudeOfFirstGridPointInDegrees",
                "iDirectionIncrementInDegrees", "jDirectionIncrementInDegrees", "iScansNegatively", "jScansPositively")
        k = tuple(eccodes.codes_get(gid, n) for n in keys) + (need_valid, len(pts))
        if k in self.cache:
            return self.cache[k]
        ni, nj, lat0, lon0, di, dj, ineg, jpos = k[:8]
        jsign = 1 if jpos else -1
        isign = -1 if ineg else 1
        idx = []
        for p in pts:
            jf = (p["lat"] - lat0) * jsign / dj
            i_f = (((p["lon"] - lon0) * isign) % 360) / di
            best, bestd = None, 1e9
            # Sea fields are missing over land: look up to 4 cells away for the nearest sea cell.
            r = 4 if need_valid else 0
            for dj_ in range(-r, r + 1):
                for di_ in range(-r, r + 1):
                    j, i = round(jf) + dj_, round(i_f) + di_
                    if not (0 <= j < nj and 0 <= i < ni):
                        continue
                    n = j * ni + i
                    v = float(values[n])
                    if need_valid and (v == missing or v != v):
                        continue
                    d = math.hypot(j - jf, i - i_f)
                    if d < bestd:
                        best, bestd = n, d
            idx.append(best)
        self.cache[k] = idx
        return idx


def fetch(stream: str, params: list[str]):
    from ecmwf.opendata import Client

    last = None
    for source in SOURCES:
        try:
            target = Path(tempfile.mkdtemp()) / f"lr-{stream}.grib2"
            kw = dict(type="fc", param=params, step=STEPS, target=str(target))
            if stream == "wave":
                kw["stream"] = "wave"
            res = Client(source=source).retrieve(**kw)
            log(f"ECMWF {stream} run {res.datetime} via {source}")
            return res.datetime, target
        except Exception as e:  # noqa: BLE001
            last = e
            log(f"ECMWF {stream} via {source} failed: {e}")
    raise RuntimeError(f"ECMWF {stream} failed on every mirror: {last}")


def latest_run():
    from ecmwf.opendata import Client

    for source in SOURCES:
        try:
            return Client(source=source).latest(type="fc", step=360, param="10u")
        except Exception as e:  # noqa: BLE001
            log(f"latest via {source} failed: {e}")
    return None


def sample(path: Path, pts, grid: Grid, need_valid: bool):
    """{(param, valid time): [value per point]}"""
    out = {}
    for msg in messages(path):
        gid = eccodes.codes_new_from_message(msg)
        try:
            name = eccodes.codes_get(gid, "shortName")
            d, t = eccodes.codes_get(gid, "validityDate"), eccodes.codes_get(gid, "validityTime")
            valid = datetime.strptime(f"{d}{t:04d}", "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
            values = eccodes.codes_get_values(gid)
            missing = eccodes.codes_get(gid, "missingValue")
            vals = []
            for n in grid.index(gid, values, missing, pts, need_valid):
                v = None if n is None else float(values[n])
                vals.append(None if v is None or v == missing or v != v or abs(v) > 1e6 else v)
            out[(name, valid)] = vals
        finally:
            eccodes.codes_release(gid)
    return out


def r1(v):
    return None if v is None else round(v, 1)


def main(out_path: str, prev_url: str | None):
    if prev_url:
        try:
            with urllib.request.urlopen(prev_url, timeout=30) as r:
                prev = json.loads(r.read())
            run = latest_run()
            if run and prev.get("run") == run.strftime("%Y%m%d%H"):
                log(f"run {prev['run']} already published: nothing to do")
                Path(out_path).parent.mkdir(parents=True, exist_ok=True)
                Path(out_path).write_text(json.dumps(prev, separators=(",", ":")), encoding="utf8")
                return
        except Exception as e:  # noqa: BLE001
            log(f"no previous file ({e}): building")

    wind_pts = load("wind-points.json")
    sea_pts = load("points.json")
    grid = Grid()

    run, atmos_file = fetch("oper", ATMOS)
    a = sample(atmos_file, wind_pts, grid, need_valid=False)
    shutil.rmtree(atmos_file.parent, ignore_errors=True)
    try:
        _, wave_file = fetch("wave", WAVE)
        w = sample(wave_file, sea_pts, grid, need_valid=True)
        shutil.rmtree(wave_file.parent, ignore_errors=True)
    except Exception as e:  # noqa: BLE001
        log(f"waves failed, publishing weather only: {e}")
        w = {}

    times = sorted({t for (_, t) in a})
    out_t = times[1:]  # the first step is only the baseline for rain
    pts_out = {}
    for i, p in enumerate(wind_pts):
        wind, wdir, gust, temp, rain = [], [], [], [], []
        for k, t in enumerate(out_t):
            u, v = a.get(("10u", t), [None] * len(wind_pts))[i], a.get(("10v", t), [None] * len(wind_pts))[i]
            if u is None or v is None:
                wind.append(None)
                wdir.append(None)
            else:
                wind.append(r1(math.hypot(u, v) * 3.6))
                wdir.append(round((math.degrees(math.atan2(-u, -v)) + 360) % 360))  # direction it blows FROM
            g = a.get(("10fg", t), [None] * len(wind_pts))[i]
            gust.append(r1(g * 3.6) if g is not None else None)
            tk = a.get(("2t", t), [None] * len(wind_pts))[i]
            temp.append(r1(tk - 273.15) if tk is not None else None)
            tp1, tp0 = a.get(("tp", t), [None] * len(wind_pts))[i], a.get(("tp", times[k]), [None] * len(wind_pts))[i]
            rain.append(r1(max(0.0, (tp1 - tp0) * 1000)) if tp1 is not None and tp0 is not None else None)  # m -> mm in 6 h
        pts_out[p["id"]] = {"wind": wind, "windDir": wdir, "gust": gust, "temp": temp, "rain": rain}
    for j, p in enumerate(sea_pts):
        if p["id"] not in pts_out or not w:
            continue
        get = lambda name, t: w.get((name, t), [None] * len(sea_pts))[j]  # noqa: E731
        pts_out[p["id"]]["wave"] = [None if get("swh", t) is None else round(get("swh", t), 2) for t in out_t]
        pts_out[p["id"]]["wavePer"] = [r1(get("mwp", t)) for t in out_t]
        pts_out[p["id"]]["waveDir"] = [None if get("mwd", t) is None else round(get("mwd", t)) for t in out_t]

    if not any(x is not None for p in pts_out.values() for x in p["wind"]):
        sys.exit("long-range: no data")
    out = {
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "run": run.strftime("%Y%m%d%H"),
        "credit": "ECMWF",
        "units": {"wind": "km/h", "gust": "km/h", "temp": "C", "rain": "mm/6h", "wave": "m", "wavePer": "s"},
        "t": [t.strftime("%Y-%m-%dT%H:%MZ") for t in out_t],
        "points": pts_out,
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(out, separators=(",", ":")), encoding="utf8")
    log(f"wrote {out_path}: {len(pts_out)} points, {len(out_t)} steps ({out['t'][0]} .. {out['t'][-1]}), run {out['run']}")


if __name__ == "__main__":
    try:
        main(sys.argv[1] if len(sys.argv) > 1 else "site/longrange.json", sys.argv[2] if len(sys.argv) > 2 else None)
    except BaseException as e:
        Path("tmp").mkdir(exist_ok=True)
        Path("tmp/longrange.err").write_text(f"{type(e).__name__}: {e}", encoding="utf8")
        raise
