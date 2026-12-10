"""The local layout's depth choices each use their own Open-Meteo series."""

from datetime import date, timedelta
import json
from types import SimpleNamespace

import pytest

from backend import dashboard_server
from backend.all_regions import dashboard_payload, pull_historical_soil_moisture, soil_moisture_common
from backend.all_regions import update_soil_moisture_forecast
from backend.database import repository


DAY = date(2026, 6, 1)
REGION = ("Indonesia", "Jambi", -1.59, 103.61)
METRICS = soil_moisture_common.SOIL_METRICS
VARIABLES = soil_moisture_common.SOIL_VARIABLES


def test_history_uses_daily_means_when_available_and_falls_back_to_hourly(monkeypatch):
    calls = []

    def fetch(_, params):
        calls.append(params)
        if "daily" in params:
            return {"daily": {"time": [DAY.isoformat()],
                              VARIABLES["0-7"] + "_mean": [0.19],
                              VARIABLES["7-28"] + "_mean": [None]}}
        return {"hourly": {"time": [f"{DAY}T00:00", f"{DAY}T01:00"],
                           VARIABLES["7-28"]: [0.21, 0.25],
                           VARIABLES["28-100"]: [0.28, 0.32]}}

    for module in (soil_moisture_common, pull_historical_soil_moisture):
        monkeypatch.setattr(module, "REGIONS", [REGION])
    monkeypatch.setattr(pull_historical_soil_moisture, "fetch_json", fetch)
    layers = pull_historical_soil_moisture.fetch_layers(DAY, DAY, list(METRICS))

    assert len(calls) == 2
    assert VARIABLES["0-7"] not in calls[1]["hourly"]
    for depth, expected in zip(METRICS, (0.19, 0.23, 0.3)):
        row = layers[depth][0]
        assert row[METRICS[depth]] == expected
        assert row["soil_depth_cm"] == depth


def test_forecast_fetches_and_publishes_all_layers_in_one_batch(monkeypatch):
    from contextlib import nullcontext

    def fetch(_, params):
        assert set(params["hourly"].split(",")) == set(VARIABLES.values())
        return {"hourly": {"time": [f"{DAY}T00:00"],
                           **{variable: [0.2] for variable in VARIABLES.values()}}}

    def publish(data_type, layers):
        assert data_type == "forecast"
        calls.append(layers)
        return sum(len(rows) for rows in layers.values())

    calls = []
    for module in (soil_moisture_common, update_soil_moisture_forecast):
        monkeypatch.setattr(module, "REGIONS", [REGION])
    monkeypatch.setattr(update_soil_moisture_forecast, "fetch_json", fetch)
    monkeypatch.setattr(repository, "tracked_run", lambda *_: nullcontext({}))
    monkeypatch.setattr(repository, "replace_weather_metrics", publish)

    update_soil_moisture_forecast.main()
    assert len(calls) == 1 and set(calls[0]) == set(METRICS.values())


def test_depth_endpoint_builds_separate_series_and_preserves_default(monkeypatch):
    values = {"rainfall_mm": 5, "temperature_mean_c": 29,
              METRICS["0-7"]: 0.12, METRICS["7-28"]: 0.23, METRICS["28-100"]: 0.31}

    def read_metric(metric):
        return [{"country": REGION[0], "region": REGION[1], "lat": REGION[2], "lon": REGION[3],
                 "date": day.isoformat(), "type": kind, "value": values[metric]}
                for day, kind in ((DAY, "historical_actual"), (DAY + timedelta(days=1), "forecast"))]

    monkeypatch.setattr(dashboard_payload, "_read", read_metric)
    monkeypatch.setattr(dashboard_server, "payload_bytes",
                        lambda: (json.dumps(dashboard_payload.build_payload()).encode(), b""))
    responses = []

    def cached(key, signature, build):
        responses.append((200, build()))
        assert key == "soil-depth:" + responses[-1][1]["soilDepthCm"]

    handler = SimpleNamespace(
        authorize=lambda _: (True, None),
        send_json=lambda status, body, **_: responses.append((status, json.loads(body) if isinstance(body, bytes) else body)),
        send_cached=cached,
    )

    for depth, expected in zip(("0-7", "7-28", "28-100"), (0.12, 0.23, 0.31)):
        handler.path = "/api/data?soil_depth=" + depth
        dashboard_server.Handler.do_GET(handler)
        status, payload = responses[-1]
        assert status == 200 and payload["soilDepthCm"] == depth
        assert payload["soilDaily"][0]["soil"] == expected
        assert payload["weekly"][0]["soil"] == expected
        assert payload["monthly"][0]["soil"] == expected

    handler.path = "/api/data?soil_depth=1-2"
    dashboard_server.Handler.do_GET(handler)
    assert responses[-1][0] == 400


def test_new_soil_depth_without_archive_is_reported_as_unavailable(monkeypatch):
    monkeypatch.setattr(dashboard_payload, "_read", lambda _: [])
    with pytest.raises(LookupError, match="0-7 cm soil-moisture history"):
        dashboard_payload.build_soil_depth_payload("0-7")


def test_forecast_layers_coexist_in_postgresql(db):
    payload = {"hourly": {"time": [f"{DAY}T00:00"]}}
    for depth, variable in VARIABLES.items():
        payload["hourly"][variable] = [float("0." + depth.replace("-", ""))]
    blocks = [payload] * len(soil_moisture_common.REGIONS)
    new_forecast = {
        metric: soil_moisture_common.native_soil_rows(blocks, "hourly", "forecast", "test", depth)
        for depth, metric in METRICS.items()
    }

    assert repository.replace_weather_metrics("forecast", new_forecast) == len(blocks) * len(METRICS)
    for depth, metric in METRICS.items():
        rows = repository.read_weather(metric, "forecast")
        assert len(rows) == len(blocks)
        assert {row["soil_depth_cm"] for row in rows} == {depth}
