"""
Builds pressure.json: hourly mean sea-level pressure (hPa) for every beach over the PAST 18 hours.

Why: the app's fish score reads the pressure trend over 12 hours, but the weather forecast it downloads
starts at "now". Right after install (or after a day without opening the app) it had no past hours, so a
barometer that fell all morning looked flat or rising. This file gives it the recent past.

Source: DWD ICON-EU (6.5 km), parameter PMSL, the first steps of each 3-hourly run (closest to analysis).
https://opendata.dwd.de - licence CC BY 4.0, credit "Deutscher Wetterdienst".
The app shifts this series to meet its own forecast at the current hour, so the two sources never jump.

Run:  pip install eccodes
      python scripts/pressure.py site/pressure.json
"""
import bz2
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import eccodes

from gusts import exists, get, grid_index, log, points

PAST_HOURS = 18
BASE = "https://opendata.dwd.de/weather/nwp/icon-eu/grib/{run:02d}/pmsl/"
FILE = "icon-eu_europe_regular-lat-lon_single-level_{stamp}_{step:03d}_PMSL.grib2.bz2"


def url_for(valid: datetime) -> str | None:
    """The freshest published run that covers this hour with a short step (0-5 h)."""
    run = valid - timedelta(hours=valid.hour % 3)
    for _ in range(3):
        step = int((valid - run).total_seconds() // 3600)
        u = BASE.format(run=run.hour) + FILE.format(stamp=run.strftime("%Y%m%d%H"), step=step)
        if exists(u):
            return u
        run -= timedelta(hours=3)
    return None


def sample(grib: bytes, pts) -> list[float | None]:
    gid = eccodes.codes_new_from_message(grib)
    try:
        values = eccodes.codes_get_values(gid)
        missing = eccodes.codes_get(gid, "missingValue")
        out = []
        for n in grid_index(gid, pts):
            v = float(values[n])
            out.append(None if v == missing or v != v or not (85000 < v < 110000) else round(v / 100, 1))  # Pa -> hPa
        return out
    finally:
        eccodes.codes_release(gid)


def main(out_path: str):
    pts = points()
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    hours = [now - timedelta(hours=h) for h in range(PAST_HOURS, -1, -1)]

    def one(valid):
        u = url_for(valid)
        if not u:
            return valid, None
        try:
            return valid, sample(bz2.decompress(get(u)), pts)
        except Exception as e:  # noqa: BLE001
            log(f"{valid:%Y-%m-%d %H}Z failed: {e}")
            return valid, None

    with ThreadPoolExecutor(6) as ex:
        rows = [r for r in ex.map(one, hours) if r[1] is not None]
    if len(rows) < 6:
        sys.exit(f"only {len(rows)} hours of pressure: not publishing")
    out = {
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "unit": "hPa",
        "credit": "Deutscher Wetterdienst (ICON-EU)",
        "t": [v.strftime("%Y-%m-%dT%H:%MZ") for v, _ in rows],
        "points": {p["id"]: [vals[i] for _, vals in rows] for i, p in enumerate(pts)},
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(out, separators=(",", ":")), encoding="utf8")
    log(f"wrote {out_path}: {len(pts)} points, {len(rows)} hours")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "site/pressure.json")
