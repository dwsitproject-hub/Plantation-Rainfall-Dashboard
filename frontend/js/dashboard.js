let DATA, cumulativeData;
const $ = selector => document.querySelector(selector);
const fmt = value => value == null ? '—' : Number(value).toLocaleString('en-GB', {maximumFractionDigits: 1});
const dayMs = 86400000;
const stamp = date => Date.parse(date + 'T00:00:00Z');
const isoDay = time => new Date(time).toISOString().slice(0,10);
const hoverTip = document.createElement('div');
hoverTip.className = 'chart-tooltip';
hoverTip.setAttribute('role','status');
document.body.append(hoverTip);

function attachHover(element, rows, describe) {
  element.onpointermove = event => {
    const box = element.getBoundingClientRect();
    const width = +element.dataset.hoverViewWidth, left = +element.dataset.hoverLeft, right = +element.dataset.hoverRight;
    const fraction = ((event.clientX-box.left)*width/box.width-left)/(width-left-right);
    const index = Math.round(Math.max(0,Math.min(1,fraction))*(rows.length-1));
    hoverTip.innerHTML = describe(rows[index]);
    hoverTip.classList.add('show');
    hoverTip.style.left = Math.max(4,Math.min(innerWidth-hoverTip.offsetWidth-6,event.clientX+10))+'px';
    hoverTip.style.top = Math.max(4,Math.min(innerHeight-hoverTip.offsetHeight-6,event.clientY-hoverTip.offsetHeight-8))+'px';
  };
  element.onpointerleave = () => hoverTip.classList.remove('show');
}

function area() { return DATA.regions.find(row=>row.key===$('#region').value); }
function populateRegions(preferred) {
  const rows = DATA.regions.filter(row=>row.country===$('#country').value)
    .sort((a,b)=>Number(b.key.startsWith('Overall '))-Number(a.key.startsWith('Overall '))||a.region.localeCompare(b.region));
  $('#region').replaceChildren(...rows.map(row=>new Option(row.key.startsWith('Overall ')?'Major plantation areas':row.region,row.key)));
  if (rows.some(row=>row.key===preferred)) $('#region').value=preferred;
}
function detailUrl(page, extra={}) {
  const row=area(), query=new URLSearchParams({country:row.country,...extra});
  if (!row.key.startsWith('Overall ')) query.set('region',row.region);
  return page+'?'+query;
}

function setupDates() {
  const dates=DATA.rainDaily.concat(DATA.temperatureDaily).map(row=>row.date).sort();
  const first=dates[0], last=dates.at(-1), origin=stamp(first), max=(stamp(last)-origin)/dayMs;
  const from=$('#dateFrom'), to=$('#dateTo'), start=$('#startHandle'), end=$('#endHandle');
  for(const input of [from,to]) {input.min=first;input.max=last;}
  for(const handle of [start,end]) {handle.min=0;handle.max=max;handle.step=1;}
  function sync() {
    start.value=(stamp(from.value)-origin)/dayMs;end.value=(stamp(to.value)-origin)/dayMs;
    start.setAttribute('aria-valuetext',from.value);end.setAttribute('aria-valuetext',to.value);
    const track=$('.slider-track');
    track.style.setProperty('--a',(max?100*start.value/max:0)+'%');
    track.style.setProperty('--b',(max?100*end.value/max:100)+'%');
  }
  function reset() {
    const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Singapore'}).format(new Date());
    to.value=today<first?first:today>last?last:today;
    from.value=[first,to.value.slice(0,4)+'-01-01'].sort().at(-1);
    sync();
  }
  reset();
  for(const [input,handle,isStart] of [[from,start,true],[to,end,false]]) {
    input.onchange=()=>{
      if(!input.value){input.value=isoDay(origin+Number(handle.value)*dayMs);}
      input.value=input.value<first?first:input.value>last?last:input.value;
      if(from.value>to.value){if(isStart)to.value=from.value;else from.value=to.value;}
      sync();drawDailyCharts();
    };
    handle.oninput=()=>{
      const offset=isStart?Math.min(+start.value,+end.value):Math.max(+start.value,+end.value);
      input.value=isoDay(origin+offset*dayMs);sync();drawDailyCharts();
    };
  }
  $('#ytd').onclick=()=>{reset();drawDailyCharts();};
}

function drawDailyCharts() {
  hoverTip.classList.remove('show');
  const from=$('#dateFrom').value,to=$('#dateTo').value,key=area().key;
  const days=new Map();
  for(let t=stamp(from);t<=stamp(to);t+=dayMs){const date=isoDay(t);days.set(date,{date});}
  for(const [metric,source] of [['rain',DATA.rainDaily],['soil',soilChartData().soilDaily],['temperature',DATA.temperatureDaily]]) {
    for(const row of source) {
      if(row.region!==key||!days.has(row.date)||!Number.isFinite(row[metric]))continue;
      const entry=days.get(row.date);entry[metric]=row[metric];entry[metric+'Type']=row.type;
    }
  }
  const rows=[...days.values()];
  dailyChart($('#chart'),rows,false);dailyChart($('#temperatureChart'),rows,true);
}

function dailyChart(element,rows,temperature) {
  const W=Math.max(250,element.clientWidth),H=Math.max(90,element.clientHeight);
  const left=31,right=temperature?12:35,top=10,bottom=19,iw=W-left-right,ih=H-top-bottom;
  const metric=temperature?'temperature':'rain', lineMetric=temperature?'temperature':'soil';
  const values=rows.map(row=>row[metric]).filter(Number.isFinite);
  const lineValues=rows.map(row=>row[lineMetric]).filter(Number.isFinite);
  if(!values.length&&!lineValues.length){element.textContent='No readings in this date range.';element.onpointermove=null;return;}
  const low=temperature?Math.floor(Math.min(...values)-.5):0;
  const high=temperature?Math.ceil(Math.max(...values)+.5):Math.max(5,Math.ceil(Math.max(...values)/5)*5);
  const lineLow=temperature?low:Math.floor((Math.min(...lineValues)-.005)*100)/100;
  const lineHigh=temperature?high:Math.ceil((Math.max(...lineValues)+.005)*100)/100;
  const x=i=>left+(rows.length===1?.5:i/(rows.length-1))*iw;
  const y=v=>top+ih*(1-(v-low)/(high-low));
  const lineY=v=>top+ih*(1-(v-lineLow)/(lineHigh-lineLow));
  let svg=`<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">`;
  for(let tick=0;tick<3;tick++){
    const v=low+(high-low)*tick/2,yy=y(v);
    svg+=`<line class="gridline" x1="${left}" x2="${W-right}" y1="${yy}" y2="${yy}"/><text class="axis" x="1" y="${yy+3}">${fmt(v)}</text>`;
    if(!temperature&&lineValues.length)svg+=`<text class="axis" x="${W-2}" text-anchor="end" y="${yy+3}">${(lineLow+(lineHigh-lineLow)*tick/2).toFixed(2)}</text>`;
  }
  const forecast=rows.findIndex(row=>row[metric+'Type']==='forecast');
  if(forecast>=0)svg+=`<rect x="${x(forecast)-1}" y="${top}" width="${Math.max(1,W-right-x(forecast)+1)}" height="${ih}" fill="#e6eeea"><title>Forecast</title></rect>`;
  if(!temperature){
    const bar=Math.min(20,Math.max(1,iw/rows.length*.7));
    for(const [i,r] of rows.entries())if(r.rain!=null)svg+=`<rect x="${x(i)-bar/2}" y="${y(r.rain)}" width="${bar}" height="${Math.max(0,top+ih-y(r.rain))}" fill="#5688a6"/>`;
  }
  const color=temperature?'#ae643b':'#327965';
  const paths={actual:'',forecast:''};
  let previous;
  for(const [i,row] of rows.entries()) {
    if(row[lineMetric]==null){previous=null;continue;}
    const point=x(i).toFixed(2)+' '+lineY(row[lineMetric]).toFixed(2);
    const kind=row[lineMetric+'Type']==='forecast'?'forecast':'actual';
    paths[kind]+=previous?`M${previous}L${point}`:'';
    if(!previous && rows[i+1]?.[lineMetric]==null)svg+=`<circle cx="${x(i)}" cy="${lineY(row[lineMetric])}" r="2.7" fill="${color}"/>`;
    previous=point;
  }
  for(const kind of ['actual','forecast']) svg+=`<path d="${paths[kind]}" fill="none" stroke="${color}" stroke-width="1.6" ${kind==='forecast'?'stroke-dasharray="4 3"':''}/>`;
  const ticks=new Set([0,Math.round((rows.length-1)/2),rows.length-1]);
  for(const i of ticks)svg+=`<text class="axis" text-anchor="${i===0?'start':i===rows.length-1?'end':'middle'}" x="${x(i)}" y="${H-3}">${new Date(rows[i].date+'T00:00:00Z').toLocaleDateString('en-GB',{day:'numeric',month:'short',timeZone:'UTC'})}</text>`;
  element.innerHTML=svg+'</svg>';
  Object.assign(element.dataset,{hoverViewWidth:W,hoverLeft:left,hoverRight:right});
  attachHover(element,rows,row=>{
    const entry=(field,label,unit)=>`<span>${label}${row[field+'Type']==='forecast'?' forecast':''} <b>${row[field]==null?'No reading':(field==='soil'?row[field].toFixed(3):fmt(row[field]))+' '+unit}</b></span>`;
    return '<strong>'+row.date+'</strong>'+(temperature?entry('temperature','Mean temperature','°C'):entry('rain','Rainfall','mm')+entry('soil','Soil moisture · '+soilDepthLabel(),'m³/m³'));
  });
}

function drawSeasons() {
  const start=+$('#baselineStart').value,end=+$('#baselineEnd').value,region=area().key;
  for(const period of ['week','month']){
    const href=detailUrl(period==='week'?'weekly-seasonality.html':'monthly-seasonality.html',
      {depth:$('#soilDepth').value,from:String(start),to:String(end)});
    $('#'+period+'Open').href=href;
    for(const [metric,suffix,unit] of [['rain','Rain','mm'],['soil','Soil','m³/m³']]){
      const id='#'+period+suffix;
      $(id+'Link').href=href;
      $(id+'Link').setAttribute('aria-label','Explore '+period+'ly '+metric+' seasonality for '+area().region);
      renderSeasonalChart(period,metric,id,unit,{region,start,end,combined:true,historySource:'Open-Meteo',compact:true,
        cutoff:metric==='soil'?soilChartData().soilLastActual:DATA.lastActual});
    }
  }
}

function drawCumulative() {
  const month=+$('#cycleMonth').value, root=$('#cumChart');
  $('#cumOpen').href=detailUrl('cumulative-rainfall.html',{month:String(month)});
  if(!cumulativeData)return;
  CumulativeChart.hideTooltip();root.replaceChildren();
  if (!cumulativeData.areas[area().key]) {
    root.textContent = 'No cumulative rainfall records for this area.';
    return;
  }
  const to=CumulativeChart.seasonYear(cumulativeData.last,month)-1;
  CumulativeChart.plot(root,cumulativeData,'regional',area().key,{month,years:[],shaded:true,fit:true,from:Math.max(+cumulativeData.first.slice(0,4),to-9),to});
}

function drawOutlook() {
  const key=area().key,body=$('#outlook');body.replaceChildren();
  const rows=DATA.regions.filter(r=>r.country===$('#country').value).sort((a,b)=>b.forecastRain-a.forecastRain);
  for(const r of rows){
    const tr=body.insertRow(),button=document.createElement('button');
    if(r.key===key)tr.className='selected';
    button.type='button';button.textContent=r.key.startsWith('Overall ')?r.country+' overall':r.region;
    button.onclick=()=>{$('#region').value=r.key;render();};
    tr.insertCell().append(button);
    for(const v of [fmt(r.forecastRain),fmt(r.avgTemperature),r.avgSoil?.toFixed(3)??'—'])tr.insertCell().textContent=v;
    const wet=r.forecastRain>180,dry=r.avgSoil!=null&&r.avgSoil<.25;
    const signal=document.createElement('span');signal.className='signal '+(wet?'wet':dry?'watch':'normal');
    signal.textContent=wet?'High rain':dry?'Dry watch':'Balanced';tr.insertCell().append(signal);
  }
}
function render(){drawDailyCharts();drawSeasons();drawCumulative();drawOutlook();}
async function init() {
  $('#overviewSource').onchange=event=>location.assign(event.target.value);
  const response=await fetch('/api/data');
  if(!response.ok)throw new Error('Regional weather is unavailable.');
  DATA=await response.json();
  $('#coverage').textContent='Actuals through '+DATA.lastActual+' · Forecast to '+DATA.forecastEnd;
  const countries=[...new Set(DATA.regions.map(r=>r.country))].sort();
  $('#country').replaceChildren(...countries.map(v=>new Option(v,v)));
  populateRegions();
  $('#country').onchange=()=>{populateRegions();render();};
  $('#region').onchange=render;
  const current=+DATA.lastActual.slice(0,4);
  const years=[...new Set(DATA.weekly.filter(r=>r.type==='historical_actual'&&r.year>=2000&&r.year<current).map(r=>r.year))].sort((a,b)=>a-b);
  for(const id of ['baselineStart','baselineEnd']){
    const select=$('#'+id);select.replaceChildren(...years.map(y=>new Option(y,y)));
    select.value=id==='baselineEnd'?years.at(-1):Math.max(years[0],years.at(-1)-9,+DATA.soilHistoryStart.slice(0,4));
    select.onchange=()=>{
      if(+$('#baselineStart').value>+$('#baselineEnd').value)$('#'+(id==='baselineStart'?'baselineEnd':'baselineStart')).value=select.value;
      drawSeasons();
    };
  }
  $('#cycleMonth').replaceChildren(...CumulativeChart.months.map((m,i)=>new Option(m,i+1)));
  $('#cycleMonth').value='7';$('#cycleMonth').onchange=drawCumulative;
  setupDates();setupSoilDepth(()=>{drawDailyCharts();drawSeasons();});
  const forecast=DATA.rainDaily.filter(r=>r.type==='forecast').map(r=>r.date).sort();
  $('#outlookDates').textContent=forecast.length?forecast[0]+' – '+forecast.at(-1):'';
  render();
  let redraw;
  window.addEventListener('resize',()=>{clearTimeout(redraw);redraw=setTimeout(()=>{drawDailyCharts();drawSeasons();drawCumulative();},100);});
  try {cumulativeData=await CumulativeChart.readDataset('regional');drawCumulative();}
  catch(error){$('#cumChart').textContent='Cumulative rainfall unavailable · '+error.message;}
}
init().catch(error=>{const box=$('#error');box.hidden=false;box.textContent=error.message;});
