// Element.append(null) writes the text "null" into the page (the h() helper skips null, the native method does not).
// A conditional child passed straight to .append() is therefore a visible bug: wrap the list in [...].filter(Boolean).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const ROOT = new URL('../../../src/pai/api/admin/static/js/', import.meta.url).pathname;
const files = [...readdirSync(ROOT).map((f) => join(ROOT, f)), ...readdirSync(join(ROOT, 'views')).map((f) => join(ROOT, 'views', f))].filter((f) => f.endsWith('.js'));

test('no .append() call has a bare `cond ? node : null` argument', () => {
  const bad = [];
  for (const f of files) {
    readFileSync(f, 'utf8').split('\n').forEach((line, i) => {
      if (/\.append\(/.test(line) && /\?[^:]*:\s*null\b/.test(line) && !/\.filter\(Boolean\)/.test(line) && !/h\('[a-z0-9]+',/.test(line.split('.append(')[0])) bad.push(`${f.replace(ROOT, '')}:${i + 1}`);
    });
  }
  assert.deepEqual(bad, []);
});
