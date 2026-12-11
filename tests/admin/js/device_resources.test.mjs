import test from 'node:test';
import assert from 'node:assert/strict';
import { downsample, withValues, fmtBytes, chartSpecs } from '../../../src/pai/api/admin/static/js/device_resources.js';

const pt = (i, o = {}) => ({ bucket_start: `2026-01-01T00:${String(i).padStart(2, '0')}:00Z`, samples: 1, cpu_avg: 10, cpu_max: 20, ...o });

test('downsample keeps small inputs and averages/maxes groups', () => {
  const few = [pt(0), pt(1)];
  assert.equal(downsample(few, 5), few);
  const many = Array.from({ length: 10 }, (_, i) => pt(i, { cpu_avg: i, cpu_max: i * 2, samples: 2 }));
  const out = downsample(many, 5);
  assert.equal(out.length, 5);
  assert.equal(out[0].cpu_avg, 0.5);
  assert.equal(out[0].cpu_max, 2);
  assert.equal(out[0].samples, 4);
  assert.equal(out[0].bucket_start, many[0].bucket_start);
});

test('nulls are not zeros', () => {
  const out = downsample([pt(0, { cpu_avg: null }), pt(1, { cpu_avg: null })], 1);
  assert.equal(out[0].cpu_avg, null);
  assert.deepEqual(withValues([pt(0, { cpu_avg: null }), pt(1)], ['cpu_avg']).length, 1);
});

test('fmtBytes', () => {
  assert.equal(fmtBytes(null), '—');
  assert.equal(fmtBytes(512), '512 B');
  assert.equal(fmtBytes(1536), '1.5 KB');
  assert.equal(fmtBytes(8 * 1024 ** 3), '8.0 GB');
});

test('chartSpecs drops charts and series without data', () => {
  const specs = chartSpecs([pt(0, { mem_used_pct_avg: 40 }), pt(1, { mem_used_pct_avg: 50 })]);
  assert.deepEqual(specs.map((s) => s.id), ['cpu']);
  assert.deepEqual(specs[0].series.map((s) => s.name), ['CPU', 'Memory']);
  assert.deepEqual(chartSpecs([]), []);
});
