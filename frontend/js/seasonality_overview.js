/* Country-grouped seasonality pages. Chart calculations are shared with the main dashboard. */
let DATA;
const $ = selector => document.querySelector(selector);
const fmt = value => Number(value).toLocaleString(undefined, {maximumFractionDigits: 1});
const period = document.body.dataset.period;
const hoverTip = document.createElement('div');
hoverTip.className = 'chart-tooltip';
hoverTip.setAttribute('role', 'status');
document.body.appendChild(hoverTip);

function attachHover(element, rows, render) {
  element.onpointermove = event => {
    if (!rows.length) return;
    const box = element.getBoundingClientRect();
    const viewWidth = Number(element.dataset.hoverViewWidth) || 100;
    const left = Number(element.dataset.hoverLeft) || 5;
    const right = Number(element.dataset.hoverRight) || 5;
    const pointerX = (event.clientX - box.left) / box.width * viewWidth;
    const ratio = Math.max(0, Math.min(1, (pointerX - left) / (viewWidth - left - right)));
    hoverTip.innerHTML = render(rows[Math.round(ratio * (rows.length - 1))]);
    hoverTip.classList.add('show');
    hoverTip.style.left = Math.min(innerWidth - hoverTip.offsetWidth - 10, event.clientX + 14) + 'px';
    hoverTip.style.top = Math.max(10, Math.min(innerHeight - hoverTip.offsetHeight - 10, event.clientY - hoverTip.offsetHeight - 14)) + 'px';
  };
  element.onpointerleave = () => hoverTip.classList.remove('show');
}

function setupYears(render) {
  const current = Number(DATA.lastActual.slice(0, 4));
  const years = [...new Set(DATA.weekly.filter(row => row.type === 'historical_actual' && row.year >= 2000 && row.year < current).map(row => row.year))].sort((a, b) => a - b);
  const options = years.map(year => `<option value="${year}">${year}</option>`).join('');
  const start = $('#overviewStart');
  const end = $('#overviewEnd');
  start.innerHTML = end.innerHTML = options;
  start.value = Math.max(years[0], years.at(-1) - 9, Number(DATA.soilHistoryStart.slice(0, 4)));
  end.value = years.at(-1);
  start.onchange = () => { if (+start.value > +end.value) end.value = start.value; render(); };
  end.onchange = () => { if (+end.value < +start.value) start.value = end.value; render(); };
}

async function init() {
  try {
    const response = await fetch('/api/data');
    DATA = await response.json();
    if (!response.ok) throw new Error(DATA.error || `HTTP ${response.status}`);
    $('#coverage').textContent = `Actuals through ${DATA.lastActual} • Forecast to ${DATA.forecastEnd}`;
    await initRainfallSeasonality();
  } catch (error) {
    $('#coverage').textContent = 'Data unavailable';
    $('#error').hidden = false;
    $('#error').textContent = `Seasonality data could not be loaded: ${error.message}`;
  }
}
init();
