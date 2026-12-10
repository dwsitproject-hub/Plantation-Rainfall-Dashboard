"""Shared helpers for the native ECMWF IFS soil-moisture pipeline."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from backend.all_regions.rainfall_common import REGIONS, response_items


SOIL_DEPTH_CM = "28-100"
SOIL_VARIABLES = {
    "0-7": "soil_moisture_0_to_7cm",
    "7-28": "soil_moisture_7_to_28cm",
    SOIL_DEPTH_CM: "soil_moisture_28_to_100cm",
}
# Keep the stored metric identifier for existing 28–100 cm data.
SOIL_METRICS = {
    "0-7": "soil_moisture_0_7_m3_m3",
    "7-28": "soil_moisture_7_28_m3_m3",
    SOIL_DEPTH_CM: "soil_moisture_m3_m3",
}


def soil_method(depth: str, section: str = "hourly") -> str:
    detail = "daily mean from Open-Meteo" if section == "daily" else "hourly values averaged by local day"
    return f"Native ECMWF IFS {depth} cm; {detail}"


def native_soil_rows(
    payload: Any,
    section: str,
    data_type: str,
    source: str,
    depth: str,
) -> list[dict[str, Any]]:
    """Read daily means or average hourly values for one layer by local calendar day."""
    variable = SOIL_VARIABLES[depth] + ("_mean" if section == "daily" else "")
    metric = SOIL_METRICS[depth]
    items = response_items(payload)
    if len(items) != len(REGIONS):
        raise RuntimeError(f"Expected {len(REGIONS)} locations, received {len(items)}")
    retrieved_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    rows: list[dict[str, Any]] = []
    for (country, region, latitude, longitude), item in zip(REGIONS, items):
        block = item.get(section, {})
        times = block.get("time", [])
        values = block.get(variable, [])
        if len(times) != len(values):
            raise RuntimeError(f"Mismatched {section} arrays for {country} / {region}")
        by_day: dict[str, list[float]] = defaultdict(list)
        for timestamp, raw_value in zip(times, values):
            if raw_value is not None:
                value = float(raw_value)
                by_day[timestamp[:10]].append(value)
        for day in sorted(by_day):
            values = by_day[day]
            rows.append({
                "country": country, "region": region,
                "latitude": f"{latitude:.2f}", "longitude": f"{longitude:.2f}",
                "date": day,
                metric: round(sum(values) / len(values), 5),
                "soil_depth_cm": depth, "data_type": data_type,
                "soil_method": soil_method(depth, section), "retrieved_at_utc": retrieved_at,
                "source": source,
            })
    if not rows:
        raise ValueError(f"Open-Meteo returned no usable native {depth} cm soil-moisture values")
    return rows
