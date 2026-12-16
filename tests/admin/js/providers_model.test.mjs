// Provider readiness / auto order / probe helpers behind the Settings badges and the Resources Providers card.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readinessChip, readinessByProvider, moveItem, toggleOrdered, probeSummary, modeText, providerRows, quotaText }
  from '../../../src/pai/api/admin/static/js/providers_model.js';

const VIEW = {
  families: [{
    family: 'maps', mode: 'auto', active: null, order: ['google', 'osm'],
    providers: [
      { provider: 'osm', state: 'ready', detail: 'ready', operations: ['geocode', 'route'], in_use: true, circuit: 'closed', last_probe: null },
      { provider: 'google', state: 'missing_key', env_var: 'MAPS__GOOGLE_API_KEY', detail: 'no API key: set MAPS__GOOGLE_API_KEY in .env',
        operations: ['geocode'], in_use: true, circuit: 'open', last_failure: "The 'google' maps provider answered HTTP 429.",
        last_probe: { ok: false, failure: 'rate_limited', message: 'HTTP 429', latency_ms: 40, at: null } },
    ],
  }],
};

test('readiness chips name the state and the .env variable to set, never a value', () => {
  assert.deepEqual(readinessChip({ state: 'ready', detail: 'ready' }), { cls: 'completed', label: 'ready', title: 'ready' });
  const missing = readinessChip(VIEW.families[0].providers[1]);
  assert.equal(missing.cls, 'failed');
  assert.equal(missing.label, 'needs key');
  assert.match(missing.title, /MAPS__GOOGLE_API_KEY/);
  assert.equal(readinessChip({ state: 'cooling_down', detail: 'x' }).cls, 'paused');
  assert.equal(readinessChip(undefined).label, 'unknown');
});

test('readiness is looked up per family and provider', () => {
  assert.equal(readinessByProvider(VIEW, 'maps').osm.state, 'ready');
  assert.deepEqual(readinessByProvider(VIEW, 'web_search'), {});
  assert.deepEqual(readinessByProvider(null, 'maps'), {});
});

test('the ranked list moves, adds and removes without losing the order of the rest', () => {
  assert.deepEqual(moveItem(['a', 'b', 'c'], 2, -1), ['a', 'c', 'b']);
  assert.deepEqual(moveItem(['a', 'b'], 0, -1), ['a', 'b']);
  assert.deepEqual(moveItem(['a', 'b'], 1, 1), ['a', 'b']);
  assert.deepEqual(toggleOrdered(['a', 'b'], 'c', true), ['a', 'b', 'c']);
  assert.deepEqual(toggleOrdered(['a', 'b', 'c'], 'b', false), ['a', 'c']);
  assert.deepEqual(toggleOrdered(['a', 'b'], 'a', true), ['b', 'a']);
});

test('the Providers card lists the order first, with circuit, last failure and last probe', () => {
  const fam = VIEW.families[0];
  assert.equal(modeText(fam), 'auto: google → osm');
  assert.equal(modeText({ mode: 'named', active: 'osm' }), 'named: osm');
  const rows = providerRows(fam);
  assert.deepEqual(rows.map((r) => r.provider), ['google', 'osm']);
  assert.equal(rows[0].circuit, 'open');
  assert.equal(rows[1].circuit, '');
  assert.match(rows[0].lastFailure, /HTTP 429/);
  assert.equal(rows[0].probe, 'failed (rate_limited): HTTP 429');
  assert.equal(probeSummary({ ok: true, latency_ms: 12 }), 'ok in 12 ms');
  assert.equal(probeSummary(null), '');
});

test('a metered provider shows its allowance and a used-up one its own chip', () => {
  assert.equal(readinessChip({ state: 'quota_exhausted', detail: 'allowance used 250 of 250' }).label, 'allowance used up');
  assert.equal(quotaText({ used: 12, limit: 1000, reserve: 20, period: 'month', resets_at: '2027-01-01T00:00:00Z' }),
    'used 12 / 1000 this month, 20 kept in reserve, renews 2027-01-01');
  assert.equal(quotaText({ used: 3, limit: 2500, reserve: 0, period: 'once', resets_at: null, expires: '2027-06-30' }),
    'used 3 / 2500 (one-time credits), lapse after 2027-06-30');
  assert.equal(quotaText(null), '');
  const fam = { mode: 'auto', strategy: 'weighted', order: ['tavily', 'serper'],
    providers: [{ provider: 'tavily', state: 'ready', quota: { used: 1, limit: 10, period: 'day', resets_at: null } }] };
  assert.equal(modeText(fam), 'auto (weighted): tavily → serper');
  assert.equal(providerRows(fam)[0].quota, 'used 1 / 10 today');
});
