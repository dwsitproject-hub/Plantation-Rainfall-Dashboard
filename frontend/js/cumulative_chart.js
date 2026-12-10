const CumulativeChart = (() => {
  const months = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
  const DAY = 86400000;
  const fmt = value => value == null ? '—' : value.toLocaleString('en-GB', {maximumFractionDigits: 1});
  const iso = timestamp => new Date(timestamp).toISOString().slice(0, 10);
  const startOf = (year, month) => Date.UTC(year, month - 1, 1);
  const seasonYear = (date, month) => +date.slice(0,4) - (+date.slice(5,7) < month ? 1 : 0);
  const yearColor = year => `hsl(${Math.round(year * 137.508) % 360} 45% 38%)`;
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  async function getJSON(path) {
    const response = await fetch(path);
    if (!response.ok) throw new Error(path + ' (HTTP ' + response.status + ')');
    return response.json();
  }

  async function readDataset(source) {
    let areas;
    if (source === 'regional') {
      areas = (await getJSON('/api/cumulative-daily')).regions;
    } else {
      const [locations, rain] = await Promise.all(['plantations','rainfall_daily'].map(name => getJSON('/inhouse/data/' + name + '.json')));
      const estates = new Map(locations.locations.map(item => [item.id, item.region]));
      const groups = new Map();
      for (const region of new Set(estates.values())) groups.set('Indonesia|' + region, new Map());
      groups.set('Overall Indonesia', new Map());
      for (const row of RainfallMetrics.prepareDaily(rain.records)) {
        const region = estates.get(row.company + row.estate);
        if (!region) continue;
        for (const area of ['Overall Indonesia', 'Indonesia|' + region]) {
          const dates = groups.get(area);
          if (!dates.has(row.date)) dates.set(row.date, {sum: 0, count: 0});
          const entry = dates.get(row.date);
          entry.sum += row.value;
          entry.count++;
        }
      }
      areas = Object.fromEntries([...groups].map(([key, dates]) => [key, {
        actual: [...dates].map(([date, item]) => [date, item.sum/item.count]), forecast: []
      }]));
    }
    const dates = Object.values(areas).filter(item => item.actual.length);
    if (!dates.length) throw new Error('No actual rainfall records available.');
    return {areas, first: dates.map(item => item.actual[0][0]).sort()[0],
      last: dates.map(item => item.actual.at(-1)[0]).sort().at(-1), cycles: new Map()};
  }

  // Compute each area once per start month. Year and shade selections only change the plotted series.
  function cyclesFor(dataset, activeSource, key, month) {
    const cacheKey = key + '/' + month;
    if (dataset.cycles.has(cacheKey)) return dataset.cycles.get(cacheKey);
    const area = dataset.areas[key];
    const sap = activeSource === 'inhouse';
    const current = seasonYear(dataset.last, month);
    const periods = new Map();
    function add(date, amount, forecast) {
      if (!Number.isFinite(amount)) return;
      const year = seasonYear(date, month);
      if (year > current || (forecast && (year !== current || date <= dataset.last))) return;
      if (!periods.has(year)) {
        const start = startOf(year,month), length = (startOf(year+1,month)-start)/DAY;
        periods.set(year, {start, length, daily: Array(length+1), actualEnd: 0});
      }
      const p = periods.get(year);
      const offset = (Date.parse(date + 'T00:00:00Z') - p.start)/DAY + 1;
      p.daily[offset] = amount;
      if (!forecast) p.actualEnd = Math.max(p.actualEnd, offset);
    }
    for (const [date, value] of area.actual) add(date,value,false);
    for (const [date, value] of area.forecast) add(date,value,true);
    for (const [year, p] of periods) {
      const firstMonthDays = (Date.UTC(year,month,1)-p.start)/DAY;
      const first = p.daily.findIndex(Number.isFinite);
      if (first < 1 || first > firstMonthDays) { periods.delete(year); continue; }
      p.totals = [0]; p.counts = [0]; p.last = 0;
      let sum = 0, days = 0;
      for (let offset=1; offset<=p.length; offset++) {
        if (p.daily[offset] != null) { sum += p.daily[offset]; days++; p.last = offset; }
        else if (!sap) break;
        p.totals[offset] = sum;
        p.counts[offset] = days;
      }
      p.actualEnd = Math.min(p.last,p.actualEnd);
      p.complete = sap ? p.actualEnd > (Date.UTC(year+1,month-2,1)-p.start)/DAY : p.actualEnd===p.length;
      if (!sap && year < current && !p.complete) periods.delete(year);
      delete p.daily;
    }
    dataset.cycles.set(cacheKey, periods);
    return periods;
  }
  function makePoints(dataset, activeSource, key, settings) {
    const month = settings.month, currentYear = seasonYear(dataset.last,month);
    const periods = cyclesFor(dataset,activeSource,key,month), current = periods.get(currentYear);
    const start = startOf(currentYear,month), length = (startOf(currentYear+1,month)-start)/DAY;
    const years = [...settings.years].sort((a,b) => b-a);
    const shaded = settings.shaded;
    const baseline = [...periods].filter(([year,p]) => shaded && year < currentYear && p.complete &&
      year >= settings.from && year <= settings.to);
    const offsets = new Set([0,length]);
    for (let d=7; d<length; d+=7) offsets.add(d);
    if (current?.actualEnd) offsets.add(current.actualEnd);
    function total(p, day) {
      if (!p) return null;
      const offset = day === length ? p.length : Math.min(day,p.length);
      if (offset > p.last) {
        if (!(activeSource==='inhouse' && day===length && p.complete)) return null;
        return p.totals[p.last];
      }
      if (offset && p.counts[offset] === p.counts[Math.max(0,offset-7)]) return null;
      return p.totals[offset];
    }
    const points = [...offsets].sort((a,b)=>a-b).map(day => {
      const values = baseline.map(([,p]) => total(p,day)).filter(Number.isFinite);
      const actual = current && day<=current.actualEnd ? total(current,day) : null;
      const forecast = activeSource==='regional' && current && day>=current.actualEnd &&
        (day===current.actualEnd || day%7===0) ? total(current,day) : null;
      return {day, date:iso(start+Math.max(day-1,0)*DAY), actual, forecast,
        count: actual==null ? null : current.counts[day],
        average:values.length ? values.reduce((a,b)=>a+b,0)/values.length : null,
        min:values.length ? Math.min(...values) : null, max:values.length ? Math.max(...values) : null,
        ...Object.fromEntries(years.map(year=>[year,total(periods.get(year),day)]))};
    });
    return {points,years,shaded,currentYear,length,month,actualEnd:current?.actualEnd || 0};
  }
  const tip = el('div','chart-tooltip');
  document.body.append(tip);
  function plot(card, dataset, activeSource, key, settings) {
    const {points,years,shaded,currentYear,length,month,actualEnd} = makePoints(dataset, activeSource, key, settings);
    const sap = activeSource === 'inhouse';
    const hasData = field => points.some(p=>p.day && p[field]!=null);
    const available = years.filter(hasData), hasBand = shaded && hasData('average');
    const hasForecast = points.some(p=>p.forecast!=null && p.day>actualEnd);
    const values = points.flatMap(p => [p.actual,p.forecast,p.max,...available.map(y=>p[y])]).filter(Number.isFinite);
    const chart = el('div','season-chart');
    chart.setAttribute('role','img'); chart.setAttribute('aria-label','Cumulative rainfall in mm for '+key);
    card.append(chart);
    if (!values.length) {chart.textContent='No readings for the selected periods.'; return;}
    const W=settings.fit ? Math.max(220,chart.clientWidth) : 365;
    const H=settings.fit ? Math.max(90,chart.clientHeight) : 186;
    const left=36,right=9,top=12,bottom=23;
    const x = day => left + (W-left-right)*day/length;
    const peak = Math.max(1,...values)*1.06;
    const y = mm => top+(H-top-bottom)*(1-mm/peak);
    function path(field) {
      let drawing=false;
      return points.map(p=>{
        if (p[field]==null) {drawing=false;return '';}
        const command=drawing?'L':'M';drawing=true;
        return command+x(p.day).toFixed(2)+' '+y(p[field]).toFixed(2);
      }).join(' ');
    }
    let svg = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">`;
    for (let i=0;i<=3;i++) {
      const mm=peak*i/3;
      svg+=`<line class="gridline" x1="${left}" x2="${W-right}" y1="${y(mm)}" y2="${y(mm)}"/><text class="axis" x="2" y="${y(mm)+4}">${Math.round(mm)}</text>`;
    }
    for (let i=0;i<12;i+=2) {
      const offset=(Date.UTC(currentYear,month-1+i,1)-startOf(currentYear,month))/DAY;
      svg+=`<text class="axis" text-anchor="middle" x="${x(offset)}" y="${H-5}">${months[(month-1+i)%12]}</text>`;
    }
    if (hasBand) {
      let segment=[];
      for (const p of [...points,{min:null}]) {
        if(p.min!=null) {segment.push(p);continue;}
        if(segment.length) {
          const bounds=[...segment.map(r=>[x(r.day),y(r.max)]),...segment.reverse().map(r=>[x(r.day),y(r.min)])];
          svg+=`<polygon class="range-band" points="${bounds.map(pair=>pair.join(',')).join(' ')}"/>`; segment=[];
        }
      }
      svg+=`<path class="average-line" d="${path('average')}"/>`;
    }
    for(const year of available) svg+=`<path class="comparison-year" data-year="${year}" fill="none" stroke="${yearColor(year)}" d="${path(year)}"/>`;
    const cls=sap?'estate-line':'current-line';
    svg+=`<path class="${cls}" d="${path('actual')}"/>`;
    if(hasForecast) svg+=`<path class="${cls} outlook-line" d="${path('forecast')}"/>`;
    chart.innerHTML=svg+'</svg>';
    const notes=el('div','chart-notes'),legend=el('div','series-key');
    notes.append(legend);card.append(notes);
    legend.append(el('strong','',sap?'Inhouse · SAP':'Open-Meteo'));
    function keyItem(cls,label,color) {
      const item=el('span'),sample=el('i',cls);
      if(color)sample.style.borderColor=color;
      item.append(sample,document.createTextNode(label));legend.append(item);
    }
    keyItem(sap?'estate-key':'regional-key',`${months[month-1]} ${currentYear} actual`);
    if(hasForecast)keyItem('forecast-key','Forecast');
    if(hasBand){keyItem('range-key',`Min–max ${settings.from}–${settings.to}`);keyItem('average-key','Mean');}
    for(const year of available)keyItem('comparison-key',String(year),yearColor(year));
    const unavailable=years.filter(year=>!available.includes(year));
    if(unavailable.length)notes.append(el('p','series-note','No comparable period for '+unavailable.join(', ')+'.'));
    if(shaded&&!hasBand)notes.append(el('p','series-note','No historical benchmark for the selected range.'));
    chart.onpointermove=event=>{
      const box=chart.getBoundingClientRect(),day=((event.clientX-box.left)/box.width*W-left)/(W-left-right)*length;
      const p=points.reduce((a,b)=>Math.abs(a.day-day)<Math.abs(b.day-day)?a:b);
      tip.replaceChildren(el('strong','',p.day?'Through '+p.date:'Period start'));
      const add=(label,v)=>{const line=el('span','',label);line.append(el('b','',v==null?'—':fmt(v)+' mm'));tip.append(line);};
      add(sap?'SAP actual':p.actual!=null?'Actual':'Actual + forecast',p.actual??p.forecast);
      if(sap && p.count!=null)tip.append(el('small','',p.count+' reporting days'));
      if(hasBand){add('Historical min',p.min);add('Historical mean',p.average);add('Historical max',p.max);}
      for(const year of available)add(String(year),p[year]);
      tip.classList.add('show');
      tip.style.left=Math.max(6,Math.min(innerWidth-tip.offsetWidth-8,event.clientX+12))+'px';
      tip.style.top=Math.max(6,Math.min(innerHeight-tip.offsetHeight-8,event.clientY+12))+'px';
    };
    chart.onpointerleave=()=>tip.classList.remove('show');
  }

  return {readDataset, plot, months, seasonYear, el, hideTooltip: () => tip.classList.remove("show")};
})();
