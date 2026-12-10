// Every admin script must at least parse. The view files are not imported by the other tests (they need a DOM), so a stray
// bracket in one of them only showed up as "This view failed to load" in the browser.
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { readdirSync, statSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '../../../src/pai/api/admin/static/js');
const files = (dir) => readdirSync(dir).flatMap((f) => {
  const p = join(dir, f);
  if (statSync(p).isDirectory()) return f === 'vendor' ? [] : files(p);
  return f.endsWith('.js') ? [p] : [];
});

test('every admin script parses', () => {
  const all = files(ROOT);
  assert.ok(all.length > 20, 'found the admin scripts');
  const bad = [];
  for (const f of all) {
    // .mjs copy: the files are ES modules, `node --check` needs to know that
    const r = spawnSync(process.execPath, ['--input-type=module', '--check'], { input: spawnSync('cat', [f]).stdout });
    if (r.status !== 0) bad.push(`${f.slice(ROOT.length + 1)}: ${r.stderr.toString().split('\n').find((l) => /Error/.test(l)) || 'syntax error'}`);
  }
  assert.deepEqual(bad, []);
});
