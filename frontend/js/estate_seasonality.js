/* Estate histories use SAP gauges. Only complete ISO weeks enter the comparison. */
class EstateSeasonality {
  constructor(plantations, rainfall, forecast, year) {
    this.locations = plantations.locations;
    this.weeks = new Map();
    this.latestActual = new Map();
    this.latestSap = new Map();
    const days = new Map(this.locations.map(location => [location.id, new Map()]));
    for (const row of RainfallMetrics.prepareDaily(rainfall.records)) {
      const id = row.company + row.estate;
      days.get(id)?.set(row.date, {value: row.value, source: 'sapDays'});
    }
    const byId = new Map(forecast.forecasts.map(item => [item.id, item]));
    for (const [id, readings] of days) {
      const source = byId.get(id);
      // SAP wins for an estate/date, including a measured zero.
      const latestSap = [...readings.keys()].sort().at(-1) || '';
      this.latestSap.set(id, latestSap);
      this.latestActual.set(id, latestSap);
      const add = (dates, values, kind) => {
        (dates || []).forEach((date, index) => {
          const value = values?.[index];
          if (readings.has(date) || !Number.isFinite(value) || isoWeek(date).year !== year) return;
          if (kind === 'externalDays') {
            if (date <= latestSap || date >= forecast.as_of_date) return;
            if (date > this.latestActual.get(id)) this.latestActual.set(id, date);
          } else if (date < forecast.as_of_date || date <= latestSap) return;
          readings.set(date, {value, source: kind});
        });
      };
      if (source) {
        add(source.actual_dates, source.actual_rainfall_mm, 'externalDays');
        add(source.forecast_dates || source.dates, source.forecast_rainfall_mm || source.rainfall_mm, 'forecastDays');
      }
      const grouped = new Map();
      for (const [date, point] of readings) {
        const info = isoWeek(date);
        const key = info.year * 100 + info.week;
        if (!grouped.has(key)) grouped.set(key, {...info, start: date, end: date, value: 0, sapDays: 0, externalDays: 0, forecastDays: 0});
        const bucket = grouped.get(key);
        bucket.value += point.value;
        bucket[point.source]++;
        if (date < bucket.start) bucket.start = date;
        if (date > bucket.end) bucket.end = date;
      }
      this.weeks.set(id, [...grouped.values()].filter(point => point.sapDays + point.externalDays + point.forecastDays === 7));
    }
    this.year = year;
  }

  inRegion(region) {
    const mapped = {'South Papua': 'Papua', 'West Sulawesi': 'Sulawesi'};
    return this.locations.filter(location => !region || (mapped[location.region] || location.region) === region);
  }

  current(locations) {
    const weeks = new Map();
    for (const location of locations) {
      for (const point of this.weeks.get(location.id)) {
        if (point.year !== this.year) continue;
        if (!weeks.has(point.week)) weeks.set(point.week, {value: 0, estates: 0, sapDays: 0, externalDays: 0, forecastDays: 0, start: point.start, end: point.end});
        const total = weeks.get(point.week);
        total.estates++;
        for (const field of ['value', 'sapDays', 'externalDays', 'forecastDays']) total[field] += point[field];
      }
    }
    for (const total of weeks.values()) total.value /= total.estates;
    return weeks;
  }

  estateRows(location, start, end) {
    const history = new Map();
    for (const point of this.weeks.get(location.id)) {
      if (point.year < start || point.year > end || point.sapDays !== 7) continue;
      if (!history.has(point.week)) history.set(point.week, []);
      history.get(point.week).push(point);
    }
    const current = this.current([location]);
    return Array.from({length: 53}, (_, i) => {
      const index = i + 1;
      const points = history.get(index) || [];
      const values = points.map(point => point.value);
      const min = values.length ? Math.min(...values) : null;
      const max = values.length ? Math.max(...values) : null;
      return {index, current: null, inhouse: current.get(index), min, max,
        average: values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null,
        minYears: points.filter(point => point.value === min).map(point => point.year),
        maxYears: points.filter(point => point.value === max).map(point => point.year)};
    });
  }
}
