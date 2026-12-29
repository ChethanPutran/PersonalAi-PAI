// A tab left open during a deploy mixes old and new modules (ISS-0463): reload once, never in a loop.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { shouldReload } from '../../../src/pai/api/admin/static/js/stale_page.js';

const NOW = 1_800_000_000_000;

test('the real link error of a missing export reloads the page', async () => {
  const old = 'data:text/javascript,export const a = 1;';
  const view = `data:text/javascript,import { toggleBranch } from ${JSON.stringify(old)};`;
  const error = await import(view).then(() => null, (e) => e);
  assert.equal(shouldReload(error, null, NOW), true);
});

test('a page that was just reloaded shows the error instead of reloading for ever', () => {
  const error = new SyntaxError('does not provide an export named x');
  assert.equal(shouldReload(error, String(NOW - 5_000), NOW), false);
  assert.equal(shouldReload(error, String(NOW - 120_000), NOW), true);
});

test('a server that cannot be reached, or a bug in a view, does not reload', () => {
  assert.equal(shouldReload(new TypeError('Failed to fetch dynamically imported module'), null, NOW), false);
  assert.equal(shouldReload(new Error('boom'), null, NOW), false);
});

test('the router asks before it shows the error', () => {
  const main = readFileSync(new URL('../../../src/pai/api/admin/static/js/main.js', import.meta.url), 'utf8');
  const caught = main.slice(main.indexOf("console.error('[admin] view failed to load'") - 200, main.indexOf('This view failed to load'));
  assert.match(caught, /reloadIfStale\(e\)/);
});
