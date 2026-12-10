// All Regions overview (frontend/js/dashboard.js): chart tooltips must cope with missing readings.
// Production error 3 Nov 2026 (Sentinel report 46d44f55): hovering the monthly history before 2017,
// where soil moisture has no data, threw "Cannot read properties of null (reading 'toFixed')".
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(__dirname, '../../frontend/js/dashboard.js'), 'utf8');

function fakeElement() {
  return {
    innerHTML: '', textContent: '', value: '', dataset: {}, style: {}, children: [],
    offsetWidth: 120, offsetHeight: 60, clientWidth: 1000, clientHeight: 200,
    classList: {add() {}, remove() {}, toggle() {}},
    setAttribute() {}, append(child) { this.children.push(child); },
    addEventListener() {}, querySelectorAll() { return []; },
    getBoundingClientRect: () => ({left: 0, top: 0, width: 1000, height: 200}),
  };
}

function loadDashboard() {
  const elements = new Map();
  const document = {
    body: fakeElement(),
    createElement: () => fakeElement(),
    querySelector: selector => {
      if (!elements.has(selector)) elements.set(selector, fakeElement());
      return elements.get(selector);
    },
    querySelectorAll: () => [],
    addEventListener() {},
  };
  const context = vm.createContext({
    document, soilDepthLabel: () => '28–100 cm', innerWidth: 1600, innerHeight: 900, console,
    fetch: () => new Promise(() => {}),  // the page's own data load never finishes; the test sets DATA
    addEventListener() {}, setTimeout, clearTimeout,
  });
  vm.runInContext(SOURCE, context);
  return {context, elements, run: code => vm.runInContext(code, context)};
}

function sweep(page, selector) {
  // Move the pointer across the whole chart; return any errors and the tooltip at each position.
  const element = page.elements.get(selector);
  const tips = [], errors = [];
  for (let k = 0; k <= 100; k++) {
    try {
      element.onpointermove({clientX: k * 10, clientY: 100});
      tips.push(page.run('hoverTip.innerHTML'));
    } catch (error) {
      errors.push(error.message);
    }
  }
  return {tips, errors};
}


const readings = Array.from({length: 20}, (_, i) => ({
  date: `2026-10-${String(i + 1).padStart(2, '0')}`,
  rain: i % 3, soil: i === 5 || i === 6 ? null : 0.300 + i / 1000,
  temperature: i === 3 ? null : 27.1,
}));

test('daily rainfall and soil moisture hover tolerates missing values and preserves the gap', () => {
  const page = loadDashboard();
  page.run(`dailyChart($('#chart'), ${JSON.stringify(readings)}, false);`);
  const {tips, errors} = sweep(page, '#chart');
  assert.deepEqual(errors, []);
  assert.ok(tips.some(tip => /Soil moisture · 28–100 cm <b>No reading/.test(tip)));
  const rendered = page.elements.get('#chart').innerHTML;
  assert.doesNotMatch(rendered, /NaN/);
  assert.match(rendered, />0\.29<\/text>/);
  assert.match(rendered, />0\.33<\/text>/);
  const path = rendered.match(/<path d="([^"]+)" fill="none" stroke="#327965"/)[1];
  assert.equal((path.match(/L/g) || []).length, 16, 'no line drawn across the missing days');
});

test('temperature hover identifies a missing reading', () => {
  const page = loadDashboard();
  page.run(`dailyChart($('#chart'), ${JSON.stringify(readings)}, true);`);
  const {tips, errors} = sweep(page, '#chart');
  assert.deepEqual(errors, []);
  assert.ok(tips.some(tip => /Mean temperature <b>No reading/.test(tip)));
});
