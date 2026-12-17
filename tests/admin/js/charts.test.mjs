// Admin charts (js/charts.js): the HUD output is byte-identical to the snapshot taken before the quiet look got its own
// charts (fixtures/charts_hud_snapshot.json), and the quiet charts follow the boards (AdminUsage bars, AdminResources lines).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { installFakeDom, serialize } from './fake_svg_dom.mjs';
import { CASES } from './fixtures/chart_cases.mjs';

installFakeDom('hud');
const { barChart, lineChart, edgeLabelIndices, quietLinePoints, quietBarHeights, normalizedLineChart, QUIET_LINE } = await import('../../../src/pai/api/admin/static/js/charts.js');
const SNAPSHOT = JSON.parse(readFileSync(new URL('./fixtures/charts_hud_snapshot.json', import.meta.url), 'utf8'));
const build = (k) => serialize((k.startsWith('line') ? lineChart : barChart)(CASES[k]));

for (const look of ['hud', undefined]) {
  test(`HUD charts are unchanged (data-look=${look ?? 'absent'})`, () => {
    installFakeDom(look);
    for (const k of Object.keys(CASES)) assert.equal(build(k), SNAPSHOT[k], k);
  });
}

test('edgeLabelIndices prints first, middle and last only', () => {
  assert.deepEqual(edgeLabelIndices(0), []);
  assert.deepEqual(edgeLabelIndices(1), [0]);
  assert.deepEqual(edgeLabelIndices(2), [0, 1]);
  assert.deepEqual(edgeLabelIndices(3), [0, 1, 2]);
  assert.deepEqual(edgeLabelIndices(14), [0, 6, 13]);
});

test('quietLinePoints maps lo..hi onto the bottom..top gridlines', () => {
  const { width, top, bottom } = QUIET_LINE;
  assert.deepEqual(quietLinePoints([0, 5, 10], { lo: 0, hi: 10 }), [[0, bottom], [width / 2, (top + bottom) / 2], [width, top]]);
  assert.deepEqual(quietLinePoints([7], { hi: 10 }), [[width / 2, 44]]);
  // a filling window: two values sit at the right end of 5 slots
  assert.deepEqual(quietLinePoints([1, 2], { lo: 1, hi: 2, slots: 5 }).map(([x]) => x), [300, 400]);
  // a flat series never divides by zero
  assert.ok(quietLinePoints([0, 0]).every(([, y]) => y === bottom));
});

test('quietBarHeights: stacked shares of the tallest total, grouped of the tallest value', () => {
  const series = [{ values: [10, 30] }, { values: [10, 10] }];
  assert.deepEqual(quietBarHeights(series, 2, true), [[25, 25], [75, 25]]);
  assert.deepEqual(quietBarHeights(series, 2, false).map((r) => r.map((v) => v.toFixed(2))), [['33.33', '33.33'], ['100.00', '33.33']]);
  assert.deepEqual(quietBarHeights([{ values: [0, -4, 'x'] }], 3), [[0], [0], [0]]);
});

test('quiet bar chart: columns with tooltips, rounded top segment, three x labels, no y axis', () => {
  installFakeDom('quiet');
  let clicked = -1;
  const el = barChart({ ...CASES.stacked, onBar: (i) => { clicked = i; } });
  const html = serialize(el);
  assert.equal(el.getAttribute('role'), 'img');
  assert.equal(el.getAttribute('aria-label'), 'Tokens');
  assert.ok(!html.includes('ch-grid') && !html.includes('ch-axis'), 'no gridlines or y labels');
  const cols = el.querySelectorAll('div').filter((d) => d.classList.contains('chq-col'));
  assert.equal(cols.length, 10);
  assert.equal(cols[6].getAttribute('title'), 'Sun\nPrompt: 1200t\nCompletion: 300t');
  const segs = cols[6].querySelectorAll('i');
  assert.deepEqual(segs.map((x) => x.getAttribute('class')), ['chq-seg ch-s0', 'chq-seg ch-s1 top']);
  assert.equal(segs[0].style.height, '80.00%');
  // a bar whose top series is zero rounds the segment below it
  assert.deepEqual(cols[9].querySelectorAll('i').map((x) => x.getAttribute('class')), ['chq-seg ch-s0 top']);
  assert.deepEqual(el.querySelectorAll('span').map((x) => x.textContent), ['Mon', 'Fri', 'Wed']);
  cols[3].listeners.find(([t]) => t === 'click')[1]();
  assert.equal(clicked, 3);
});

test('quiet line chart: three solid gridlines, polylines without dots, hover strips, top and zero labels', () => {
  installFakeDom('quiet');
  const el = lineChart(CASES.line);
  const html = serialize(el);
  assert.equal(el.getAttribute('aria-label'), 'Chart');
  assert.ok(html.includes('d="M0 20H400M0 60H400M0 100H400"'));
  assert.ok(!html.includes('circle'));
  const lines = el.querySelectorAll('polyline');
  assert.deepEqual(lines.map((l) => l.getAttribute('class')), ['chq-line ch-s3 k0', 'chq-line ch-s2 k1']);
  assert.equal(el.querySelectorAll('rect').length, 5);
  assert.equal(el.querySelectorAll('title')[3].textContent, 'c4\nCost: $0.9\nTotal: $1.6');
  assert.deepEqual(el.querySelectorAll('span').map((x) => x.textContent), ['$2', '$0', '1', '3', '5']);
});

test('quiet empty charts keep the frame and the label', () => {
  installFakeDom('quiet');
  assert.equal(barChart({ ...CASES.empty, ariaLabel: 'Nothing' }).getAttribute('aria-label'), 'Nothing');
  assert.equal(lineChart(CASES.empty).querySelectorAll('polyline').length, 0);
});

test('normalizedLineChart scales each series on its own, labelled by the first', () => {
  installFakeDom('quiet');
  const el = normalizedLineChart({ series: [{ values: [500, 600], digits: 0 }, { values: [3, 9, 6] }], slots: 60, ariaLabel: 'Process' });
  const [a, b] = el.querySelectorAll('polyline').map((l) => l.getAttribute('points'));
  assert.equal(a, '393.2,100 400,20');
  assert.equal(b.split(' ').length, 3);
  assert.deepEqual(el.querySelectorAll('span').map((x) => x.textContent), ['600', '500']);
});
