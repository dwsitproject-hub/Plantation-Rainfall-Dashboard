"""Coverage for the daily rainfall document used by the cumulative cards."""

from datetime import date

from backend import dashboard_server
from backend.all_regions import cumulative_rainfall_data


def test_cumulative_daily_uses_shared_days_and_requires_regional_access(monkeypatch):
    actual, gap, forecast = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)
    snapshot = {
        ("Indonesia", "historical_actual"): {
            "Jambi": {actual: [12.0], gap: [7.0]},
            "Riau": {actual: [20.0]},
        },
        ("Indonesia", "forecast"): {
            "Jambi": {forecast: [3.0]},
            "Riau": {forecast: [9.0]},
        },
    }
    monkeypatch.setattr(cumulative_rainfall_data, "MAJOR_PLANTATION_REGIONS", {"Indonesia": {"Jambi", "Riau"}})
    monkeypatch.setattr(cumulative_rainfall_data, "current_snapshot", lambda: ("test", snapshot))

    path = "/api/cumulative-daily"
    assert dashboard_server.required_sections(path) == ("all_regions",)
    _, signature, build = dashboard_server.shared_documents()[path]
    assert signature() == "test"
    regions = build()["regions"]
    assert regions["Overall Indonesia"] == {
        "actual": [["2026-06-01", 16.0]],
        "forecast": [["2026-06-03", 6.0]],
    }
    assert regions["Indonesia|Jambi"]["actual"][-1] == ["2026-06-02", 7.0]
