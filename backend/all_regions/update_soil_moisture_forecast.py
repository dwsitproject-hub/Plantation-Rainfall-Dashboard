"""Refresh the three native ECMWF IFS soil-moisture forecasts."""

from __future__ import annotations

from datetime import date, timedelta

from backend import config
from backend.all_regions.rainfall_common import REGIONS, fetch_json
from backend.all_regions.soil_moisture_common import SOIL_METRICS, SOIL_VARIABLES, native_soil_rows
from backend.database import repository

FORECAST_URL = config.OPEN_METEO_ECMWF_URL


def main() -> None:
    start = date.today()
    end = start + timedelta(days=config.ALL_REGIONS_FORECAST_DAYS)
    payload = fetch_json(FORECAST_URL, {
        "latitude": ",".join(str(r[2]) for r in REGIONS),
        "longitude": ",".join(str(r[3]) for r in REGIONS),
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "hourly": ",".join(SOIL_VARIABLES.values()), "timezone": "auto",
    })
    rows_by_metric = {
        metric: native_soil_rows(payload, "hourly", "forecast",
                                 "Open-Meteo ECMWF Forecast API / IFS HRES", depth)
        for depth, metric in SOIL_METRICS.items()
    }
    with repository.tracked_run("all_regions", "soil_moisture_forecast") as run:
        run["rows"] = repository.replace_weather_metrics("forecast", rows_by_metric)
    print(f"Stored {run['rows']:,} soil-moisture forecast rows ({start} to {end})")


if __name__ == "__main__":
    main()
