async function initRainfallSeasonality() {
  const weekly = period === 'week';
  const countries = ['Indonesia', 'Malaysia', 'Thailand'];
  const regions = DATA.regions.filter(area => !area.key.startsWith('Overall ')).sort((a, b) => a.region.localeCompare(b.region));
  const year = isoWeek(DATA.lastActual).year;
  let estates, loadingEstates = false, plantationError = '', chartNumber;
  const compareInhouse = $('#compareInhouse');
  const canViewInhouse = (await window.dashboardSession)?.sections.includes('inhouse');
  compareInhouse.checked = canViewInhouse && weekly && new URLSearchParams(location.search).get('data') === 'inhouse';
  const showHistory = $('#showHistory');
  const selectedYears = new Set();
  const areaSelect = $('#overviewRegion');
  const root = $('#regionSections');
  $('#coverage').textContent = `Regional actuals through ${DATA.lastActual} · Forecast to ${DATA.forecastEnd}`;
  areaSelect.add(new Option('All countries', ''));
  for (const country of countries) {
    const group = document.createElement('optgroup');
    group.label = country;
    group.append(new Option(country + ' · all regions', country));
    regions.filter(area => area.country === country).forEach(area => group.append(new Option(area.region, area.key)));
    areaSelect.append(group);
  }

  function urlFor(country = '', region = '', details = false) {
    const url = new URL(location.href);
    for (const key of ['country', 'region', 'estates']) url.searchParams.delete(key);
    if (country) url.searchParams.set('country', country);
    if (region) url.searchParams.set('region', region);
    if (details) url.searchParams.set('estates', '1');
    return url.pathname + url.search;
  }
  function route() {
    const params = new URLSearchParams(location.search);
    const country = countries.includes(params.get('country')) ? params.get('country') : '';
    const region = regions.find(area => area.country === country && area.region === params.get('region'));
    return {country, region, details: canViewInhouse && weekly && country === 'Indonesia' && region && params.get('estates') === '1'};
  }
  function navigate(href) {
    history.pushState(null, '', href);
    render();
    window.scrollTo(0, 0);
    root.focus({preventScroll: true});
  }
  function element(tag, className, value) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (value) el.textContent = value;
    return el;
  }
  function link(label, href, style = '') {
    const el = element('a', style, label);
    el.href = href;
    el.dataset.drill = '';
    return el;
  }
  function setOptions(control, options, allLabel) {
    const previous = control.value;
    control.replaceChildren(new Option(allLabel, ''), ...options.map(([value, label]) => new Option(label, value)));
    control.value = options.some(([value]) => value === previous) ? previous : '';
  }
  function selection(region, showEstates) {
    $('#plantationFilters').hidden = !estates || !showEstates;
    if (!estates || !showEstates) return [];
    const available = estates.inRegion(region?.region).sort((a, b) => a.id.localeCompare(b.id));
    const companies = [...new Set(available.map(item => item.company))].sort();
    setOptions($('#company'), companies.map(value => [value, value]), 'All companies');
    const inCompany = available.filter(item => !$('#company').value || item.company === $('#company').value);
    setOptions($('#estate'), inCompany.map(item => [item.id, item.id + ' · ' + item.name]), 'All estates');
    return inCompany.filter(item => !$('#estate').value || item.id === $('#estate').value);
  }
  function legend(parent, source, items) {
    const key = element('div', 'series-key');
    key.append(element('strong', '', source));
    for (const [style, label, color] of items) {
      const item = element('span');
      const swatch = element('i', style);
      if (color) swatch.style.borderColor = color;
      item.append(swatch, document.createTextNode(label));
      key.append(item);
    }
    parent.append(key);
  }
  function comparisonLines(region, metric, estate) {
    const lines = new Map([...selectedYears].sort((a, b) => b - a).map(year => [year, {
      year, color: `hsl(${Math.round(year * 137.508) % 360} 45% 38%)`, weeks: new Map()
    }]));
    if (!lines.size) return [];
    if (estate) {
      for (const point of estates.weeks.get(estate.id)) {
        if (point.sapDays === 7) lines.get(point.year)?.weeks.set(point.week, point.value);
      }
    } else {
      const source = metric === 'soil' ? soilChartData() : DATA;
      for (const row of weekly ? source.weekly : source.monthly) {
        if (row.region !== region || row.type === 'forecast' || !Number.isFinite(row[metric])) continue;
        if (weekly && metric === 'soil' && row.weekStart < source.soilHistoryStart) continue;
        const y = weekly ? row.year : Number(row.month.slice(0,4));
        const index = weekly ? row.week : Number(row.month.slice(5,7));
        lines.get(y)?.weeks.set(index, row[metric]);
      }
    }
    return [...lines.values()];
  }
  function chart(container, area, metric, locations, estate) {
    const soil = metric === 'soil';
    const block = element('div', 'metric-chart');
    const title = soil ? 'Soil moisture seasonality' : 'Rainfall seasonality';
    block.append(element('h3', '', title), element('p', 'metric-unit', soil ? soilDepthLabel() + ' · m³/m³' : (weekly ? 'Weekly total · mm' : 'Monthly total · mm')));
    const plot = element('div', 'season-chart');
    plot.id = 'season-plot-' + chartNumber++;
    plot.setAttribute('role', 'img');
    plot.setAttribute('aria-label', title + ' · ' + (estate?.id || area.region));
    block.append(plot);
    container.append(block);
    const start = +$('#overviewStart').value, end = +$('#overviewEnd').value;
    const rows = estate ? estates.estateRows(estate, start, end) : seasonalRows(area.key, metric, period, start, end);
    if (!estate && !soil && locations.length) {
      const current = estates.current(locations);
      rows.forEach(row => { row.inhouse = current.get(row.index); });
    }
    const cutoff = estate ? estates.latestActual.get(estate.id) : soil ? soilChartData().soilLastActual : DATA.lastActual;
    const comparisons = comparisonLines(area.key, metric, estate);
    const available = comparisons.filter(line => line.weeks.size);
    const source = estate ? 'Inhouse · SAP' : 'Open-Meteo';
    renderSeasonalChart(period, metric, '#' + plot.id, soil ? 'm³/m³' : 'mm', {
      region: area.key, start, end, rows, combined: true, estateOnly: !!estate, estateCount: soil ? 0 : locations.length,
      cutoff, comparisons: available, historySource: source, showHistory: showHistory.checked
    });
    if (!estate) {
      const keys = [['regional-key', 'Current ' + year]];
      if (rows.some(row => row.forecastDays)) keys.push(['forecast-key', 'Forecast']);
      legend(block, soil ? 'Open-Meteo · ECMWF' : 'Open-Meteo', keys);
    }
    if (rows.some(row => row.inhouse)) {
      const keys = [['estate-key', 'Current ' + year]];
      if (rows.some(row => row.inhouse?.forecastDays)) keys.push(['estate-forecast-key', 'Forecast']);
      legend(block, 'Inhouse', keys);
    }
    const historyKeys = showHistory.checked ? [['range-key', `Min–max ${start}–${end}`], ['average-key', 'Mean']] : [];
    historyKeys.push(...available.map(line => ['comparison-key', String(line.year), line.color]));
    if (historyKeys.length) legend(block, source + ' history', historyKeys);
    const missing = comparisons.filter(line => !line.weeks.size);
    if (missing.length) block.append(element('p', 'series-note', 'No historical ' + (soil ? 'soil moisture' : 'rainfall') +
      ' for ' + missing.map(line => line.year).join(', ') + '.'));
  }
  function areaCard(area, overall, selected) {
    const card = element('article', 'panel area-card');
    root.append(card);
    const header = element('div', 'area-heading');
    const heading = element('div');
    heading.append(element('h2', '', overall ? area.country : area.region));
    let locations = [];
    if (area.country === 'Indonesia' && compareInhouse.checked && estates) {
      const eligible = new Set(overall ? selected : estates.inRegion(area.region));
      locations = selected.filter(item => eligible.has(item));
    }
    const descriptor = overall ? 'Major plantation areas' : area.country;
    const latestSap = locations.map(item => estates.latestSap.get(item.id)).filter(Boolean).sort().at(-1);
    heading.append(element('p', '', [descriptor, locations.length ? locations.length + ' inhouse estates' : '',
      latestSap ? 'Latest SAP ' + latestSap : ''].filter(Boolean).join(' · ')));
    header.append(heading);
    if (overall) header.append(link('View Region Details →', urlFor(area.country), 'detail-link'));
    else if (canViewInhouse && weekly && area.country === 'Indonesia') header.append(link('View Inhouse Estate Details →', urlFor(area.country, area.region, true), 'detail-link'));
    const grid = element('div', 'season-grid');
    card.append(header, grid);
    chart(grid, area, 'rain', locations);
    chart(grid, area, 'soil', []);
  }
  function render() {
    hoverTip.classList.remove('show');
    $('#historyWindow').hidden = !showHistory.checked;
    const {country, region, details} = route();
    const canCompare = canViewInhouse && weekly && (!country || country === 'Indonesia');
    $('#inhouseSwitch').hidden = !canCompare || !!details;
    const showEstates = canCompare && (details || compareInhouse.checked);
    const selected = selection(region, showEstates);
    const trail = $('#areaTrail');
    trail.replaceChildren();
    trail.append(country ? link('All countries', urlFor()) : element('strong', '', 'All countries'));
    if (country) trail.append(region ? link(country, urlFor(country)) : element('strong', '', country));
    if (region) trail.append(details ? link(region.region, urlFor(country, region.region)) : element('strong', '', region.region));
    if (details) trail.append(element('strong', '', 'Inhouse estates'));
    areaSelect.value = region?.key || country;
    chartNumber = 0;
    root.replaceChildren();
    const note = $('#estateDataStatus');
    note.textContent = showEstates && !estates ? plantationError || 'Loading inhouse rainfall…' : '';
    if (showEstates && !estates && !loadingEstates && !plantationError) loadEstates();
    if (showEstates && !details && estates && region && !selected.length) note.textContent = 'No inhouse estates match this selection.';
    if (details) {
      if (!estates) return;
      const available = estates.inRegion(region.region);
      if (!available.length || !selected.length) {
        root.append(element('p', 'panel estate-empty', available.length ? 'No estates match the selected filters.' : 'No estate in that region.'));
        return;
      }
      const grid = element('div', 'estate-grid');
      root.append(grid);
      for (const item of selected) {
        const card = element('article', 'panel estate-card');
        card.append(element('h2', '', item.company + ' / ' + item.estate + ' · ' + item.name));
        grid.append(card);
        chart(card, region, 'rain', [item], item);
      }
    } else if (!country) {
      for (const name of countries) {
        const overall = DATA.regions.find(area => area.key === 'Overall ' + name);
        if (overall) areaCard(overall, true, selected);
      }
    } else {
      const areas = region ? [region] : regions.filter(area => area.country === country);
      areas.forEach(area => areaCard(area, false, selected));
    }
    if (root.childElementCount) {
      const method = element('p', 'season-method', (weekly ? 'Weeks run Monday–Sunday.' : 'Monthly points cover complete calendar months.') + ' Dashed current-year segments include forecast days.');
      if (showHistory.checked) method.append(' History from and History to set the shaded range and historical mean.');
      if ((!country || country === 'Indonesia') && selected.length) method.append(' Inhouse averages estates with seven daily readings. Hover over a week for its SAP, gap-fill and forecast coverage.');
      root.append(method);
    }
  }
  areaSelect.onchange = () => {
    const area = regions.find(item => item.key === areaSelect.value);
    navigate(area ? urlFor(area.country, area.region) : urlFor(areaSelect.value));
  };
  $('#company').onchange = () => { $('#estate').value = ''; render(); };
  $('#estate').onchange = render;
  compareInhouse.onchange = () => { plantationError = ''; render(); };
  showHistory.onchange = render;
  document.querySelector('main').addEventListener('click', event => {
    const el = event.target.closest('a[data-drill]');
    if (!el || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(el.href);
  });
  root.tabIndex = -1;
  window.addEventListener('popstate', render);
  setupYears(render);
  const setYears = setupYearComparison(selectedYears, render);
  setYears([...$('#overviewStart').options].map(option => +option.value).filter(value => value < year));
  const params = new URLSearchParams(location.search);
  const from = params.get('from'), to = params.get('to');
  const yearChoices = new Set([...$('#overviewStart').options].map(option => option.value));
  if (yearChoices.has(from) && yearChoices.has(to) && +from <= +to) {
    $('#overviewStart').value = from;
    $('#overviewEnd').value = to;
  }
  setupSoilDepth(render);
  const depth = params.get('depth');
  if (depth && [...$('#soilDepth').options].some(option => option.value === depth) && $('#soilDepth').value !== depth) {
    $('#soilDepth').value = depth;
    $('#soilDepth').dispatchEvent(new Event('change'));
  }
  render();
  async function loadEstates() {
    loadingEstates = true;
    try {
      const [locations, rainfall, forecast] = await Promise.all(['plantations', 'rainfall_daily', 'forecast_14day'].map(async name => {
        const response = await fetch('/inhouse/data/' + name + '.json');
        if (!response.ok) throw new Error(name + ' (HTTP ' + response.status + ')');
        return response.json();
      }));
      estates = new EstateSeasonality(locations, rainfall, forecast, year);
    } catch (error) {
      plantationError = 'Inhouse data unavailable · ' + error.message;
    } finally {
      loadingEstates = false;
      render();
    }
  }
}
