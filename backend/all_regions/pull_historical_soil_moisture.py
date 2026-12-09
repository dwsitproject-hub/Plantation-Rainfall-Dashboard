"""Download historical soil moisture for the three native ECMWF IFS layers.

Incremental: in each calendar year that is incomplete in the database, only the days
from HISTORY_OVERLAP_DAYS before the first missing day are downloaded and upserted
(new or changed values only).
"""

from __future__ import annotations

import argparse
import time
from collections import defaultdict
from datetime import date, timedelta

from backend import config
from backend.all_regions.rainfall_common import REGIONS, fetch_json
from backend.all_regions.soil_moisture_common import (
    SOIL_DEPTH_CM, SOIL_METRICS, SOIL_VARIABLES, native_soil_rows, soil_method,
)
from backend.database import repository

ARCHIVE_URL = config.OPEN_METEO_ARCHIVE_URL
MODEL = "ecmwf_ifs"
SOURCE = "Open-Meteo Historical Weather API / ECMWF IFS"
EARLIEST_IFS_DATE = date(2017, 1, 1)


def first_missing_day(keys: set, start: date, end: date) -> date:
    """First day in start..end for which some region has no stored value."""
    per_day: dict[str, int] = {}
    for _, _, day in keys:
        per_day[day] = per_day.get(day, 0) + 1
    day = start
    while day <= end and per_day.get(day.isoformat(), 0) >= len(REGIONS):
        day += timedelta(days=1)
    return day


def fetch_layers(start: date, end: date, depths: list[str]) -> dict[str, list[dict]]:
    params = {
        "latitude": ",".join(str(r[2]) for r in REGIONS),
        "longitude": ",".join(str(r[3]) for r in REGIONS),
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "models": MODEL, "timezone": "auto",
    }
    expected = ((end - start).days + 1) * len(REGIONS)
    result = {}
    # Use the same daily-mean source as the local dashboard for shallower layers
    # when available. The early IFS period may require hourly values.
    daily_depths = [depth for depth in depths if depth != SOIL_DEPTH_CM]
    if daily_depths and start != EARLIEST_IFS_DATE:
        payload = fetch_json(ARCHIVE_URL, {
            **params, "daily": ",".join(SOIL_VARIABLES[depth] + "_mean" for depth in daily_depths),
        })
        for depth in daily_depths:
            try:
                rows = native_soil_rows(payload, "daily", "historical_actual", SOURCE, depth)
            except (ValueError, RuntimeError):
                continue  # Try hourly data if the daily variable is missing or incomplete.
            if len(rows) == expected:
                result[depth] = rows

    remaining = [depth for depth in depths if depth not in result]
    if remaining:
        payload = fetch_json(ARCHIVE_URL, {
            **params, "hourly": ",".join(SOIL_VARIABLES[depth] for depth in remaining),
        })
        for depth in remaining:
            rows = native_soil_rows(payload, "hourly", "historical_actual", SOURCE, depth)
            if len(rows) != expected:
                raise RuntimeError(f"Incomplete {depth} cm soil-moisture history for {start} to {end}")
            result[depth] = rows
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Pull historical daily soil moisture.")
    parser.add_argument("--start-date", default=config.SOIL_MOISTURE_START_DATE)
    parser.add_argument("--end-date", default=(date.today() - timedelta(days=1)).isoformat())
    args = parser.parse_args()
    start, end = date.fromisoformat(args.start_date), date.fromisoformat(args.end_date)
    if start < EARLIEST_IFS_DATE:
        raise SystemExit("ECMWF IFS history is available from 2017-01-01")
    if start > end or end >= date.today():
        raise SystemExit("Use a valid range ending no later than yesterday")

    coverage = {}
    for depth, metric in SOIL_METRICS.items():
        methods = {soil_method(depth), soil_method(depth, "daily")}
        coverage[depth] = {
            (row["country"], row["region"], row["date"])
            for row in repository.read_weather(metric, "historical_actual",
                                               date_from=start.isoformat(), date_to=end.isoformat())
            if row["soil_depth_cm"] == depth and row["soil_method"] in methods
        }

    written = 0
    with repository.tracked_run("all_regions", "historical_soil_moisture") as run:
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(end, date(chunk_start.year, 12, 31))
            missing = defaultdict(list)
            for depth, keys in coverage.items():
                first = first_missing_day(keys, chunk_start, chunk_end)
                if first <= chunk_end:
                    fetch_start = max(chunk_start, first - timedelta(days=config.HISTORY_OVERLAP_DAYS))
                    missing[fetch_start].append(depth)
            for fetch_start, depths in sorted(missing.items()):
                for depth, rows in fetch_layers(fetch_start, chunk_end, depths).items():
                    changed = repository.upsert_weather(SOIL_METRICS[depth], "historical_actual", rows)
                    written += changed
                    print(f"Soil moisture {depth} cm, {fetch_start} to {chunk_end}: "
                          f"{len(rows):,} downloaded, {changed:,} new or changed")
                time.sleep(1.5)
            chunk_start = chunk_end + timedelta(days=1)
        run["rows"] = written
    print(f"Historical soil moisture up to date ({written:,} rows refreshed)")


if __name__ == "__main__":
    main()
