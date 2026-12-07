const $ = selector => document.querySelector(selector);
const countries = ['Indonesia', 'Malaysia', 'Thailand'];
const selectedYears = new Set();
const datasets = new Map();
let dataset, activeSource, setYears, loadVersion = 0;
const {months, seasonYear, el, readDataset} = CumulativeChart;
function options(select, items, previous) {
  select.replaceChildren(...items.map(([key, label]) => new Option(label, key)));
  if (items.some(([key]) => String(key) === previous)) select.value = previous;
}
function route() {
  const url=new URL(location.href);
  const source=url.searchParams.get('data')==='inhouse'?'inhouse':'regional';
  return {source,country:url.searchParams.get('country')||'',region:url.searchParams.get('region')||''};
}
function hrefFor(source,country='',region='') {
  const url=new URL(location.href);
  for(const [key,value] of Object.entries({data:source==='inhouse'?source:'',country,region}))
    if(value)url.searchParams.set(key,value);else url.searchParams.delete(key);
  return url.pathname+url.search;
}
function drill(label,href,cls) {
  const link=el('a',cls,label);link.href=href;link.dataset.drill='';return link;
}
function render() {
  if(!dataset)return;
  CumulativeChart.hideTooltip();
  const root=$('#regionSections'),trail=$('#areaTrail'),state=route();
  const validCountries=countries.filter(name=>dataset.areas['Overall '+name]);
  const country=validCountries.includes(state.country)?state.country:'';
  const regions=Object.keys(dataset.areas).filter(key=>country && key.startsWith(country+'|')).map(k=>k.split('|')[1]).sort();
  const region=regions.includes(state.region)?state.region:'';
  options($('#country'),[['','All countries'],...validCountries.map(v=>[v,v])],country);
  options($('#region'),[['','All regions'],...regions.map(v=>[v,v])],region);
  $('#region').disabled=!country;
  $('#historyWindow').hidden=!$('#showHistory').checked;
  trail.replaceChildren(country?drill('All countries',hrefFor(activeSource)):el('strong','','All countries'));
  if(country)trail.append(region?drill(country,hrefFor(activeSource,country)):el('strong','',country));
  if(region)trail.append(el('strong','',region));
  root.replaceChildren();
  function cardFor(name,key,overall) {
    const card=el('article','panel area-card'),head=el('div','area-heading');
    const title=el('div');title.append(el('h2','',name));head.append(title);card.append(head);root.append(card);
    if(!dataset.areas[key]) {card.append(el('p','metric-unit','No inhouse plantations in this country.'));return;}
    if(overall)head.append(drill('View regions →',hrefFor(activeSource,name),'detail-link'));
    const last=dataset.areas[key].actual.at(-1)?.[0];
    title.append(el('p','','mm'+(last?' · Actuals to '+last:'')));
    CumulativeChart.plot(card, dataset, activeSource, key, {
      month: +$('#startMonth').value, years: selectedYears, shaded: $('#showHistory').checked,
      from: +$('#overviewStart').value, to: +$('#overviewEnd').value
    });
  }
  if(!country)validCountries.forEach(name=>cardFor(name,'Overall '+name,true));
  else (region?[region]:regions).forEach(name=>cardFor(name,country+'|'+name,false));
}
function setupYears() {
  const month=+$('#startMonth').value;
  const end=seasonYear(dataset.last,month)-1, first=+dataset.first.slice(0,4);
  const years=Array.from({length:Math.max(0,end-first+1)},(_,i)=>first+i);
  const opts=years.map(v=>[v,String(v)]);
  for(const [id,defaultYear] of [['#overviewStart',Math.max(first,end-9)],['#overviewEnd',end]]) {
    const select=$(id), previous=+select.value;
    options(select,opts,String(years.includes(previous)?previous:defaultYear));
  }
  setYears(years);
}
async function load() {
  const version=++loadVersion;
  const canViewInhouse = (await window.dashboardSession)?.sections.includes('inhouse');
  if (version !== loadVersion) return;
  const source = canViewInhouse ? route().source : 'regional';
  $('#source').value=source;
  if(source===activeSource && dataset){render();return;}
  dataset=null;activeSource=source;
  $('#regionSections').replaceChildren();$('#areaTrail').replaceChildren();$('#method').textContent='';
  $('#error').hidden=true;$('#coverage').textContent='Loading rainfall data…';
  try {
    if(!datasets.has(source))datasets.set(source,readDataset(source).catch(err=>{datasets.delete(source);throw err;}));
    const loaded=await datasets.get(source);
    if(version!==loadVersion)return;
    dataset=loaded;
    $('#coverage').textContent=(source==='regional'?'Open-Meteo':'SAP')+' actuals through '+dataset.last;
    $('#method').textContent=source==='inhouse'
      ? 'Totals sum daily averages across reporting estates. Missing SAP readings are excluded. The historical band uses periods with readings in both the first and last months.'
      : 'Country totals accumulate average daily rainfall across major plantation regions. Dashed segments include forecast rainfall through the last complete seven-day block.';
    setupYears();render();
  } catch(e) {
    if(version!==loadVersion)return;
    $('#error').hidden=false;$('#error').textContent='Cumulative rainfall could not be loaded: '+e.message;
    $('#coverage').textContent='Data unavailable';
  }
}
function navigate(href) {history.pushState(null,'',href);load();window.scrollTo(0,0);}
options($('#startMonth'),months.map((m,i)=>[i+1,m]),new URLSearchParams(location.search).get('month') || '7');
$('#source').onchange=()=>navigate(hrefFor($('#source').value));
$('#country').onchange=()=>navigate(hrefFor(activeSource,$('#country').value));
$('#region').onchange=()=>navigate(hrefFor(activeSource,$('#country').value,$('#region').value));
$('#startMonth').onchange=()=>{if(dataset){dataset.cycles.clear();setupYears();render();}};
$('#showHistory').onchange=()=>{$('#historyWindow').hidden=!$('#showHistory').checked;render();};
for(const id of ['overviewStart','overviewEnd'])$('#'+id).onchange=()=>{
  if(+$('#overviewStart').value>+$('#overviewEnd').value)$('#'+(id==='overviewStart'?'overviewEnd':'overviewStart')).value=$('#'+id).value;
  render();
};
$('main').addEventListener('click',event=>{
  const link=event.target.closest('a[data-drill]');
  if(!link||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
  event.preventDefault();navigate(link.href);
});
window.addEventListener('popstate',load);
setYears=setupYearComparison(selectedYears,render);
load();
