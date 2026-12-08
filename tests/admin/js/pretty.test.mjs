import test from 'node:test';
import assert from 'node:assert/strict';
import { tryParseJson, deepParse, prettyText, rawText } from '../../../src/pai/api/admin/static/js/pretty.js';

test('tryParseJson only accepts objects and arrays', () => {
  assert.deepEqual(tryParseJson('{"a":1}'), { a: 1 });
  assert.deepEqual(tryParseJson(' [1,2] '), [1, 2]);
  assert.equal(tryParseJson('42'), undefined);
  assert.equal(tryParseJson('{broken'), undefined);
});
test('deepParse expands JSON held in strings', () => {
  assert.deepEqual(deepParse({ response: '[{"id":"t1","parameters":{"x":1}}]' }), { response: [{ id: 't1', parameters: { x: 1 } }] });
});
test('prettyText indents, rawText does not', () => {
  assert.equal(prettyText('{"a":1}'), '{\n  "a": 1\n}');
  assert.equal(rawText({ a: 1 }), '{"a":1}');
  assert.equal(prettyText('plain\ntext'), 'plain\ntext');
});

import { cutInfo, collectRefs, restoreFull } from '../../../src/pai/api/admin/static/js/pretty.js';

test('cut markers are recognised, with and without a reference', () => {
  assert.deepEqual(cutInfo('abc…[+120, full:0123456789abcdef]'), { more: 120, ref: '0123456789abcdef', text: 'abc' });
  assert.equal(cutInfo('abc…[+120]').ref, null);
  assert.equal(cutInfo('plain'), null);
});
test('collectRefs finds refs anywhere and restoreFull puts the full text back', () => {
  const v = { a: 'x…[+5, full:aaaaaaaaaaaaaaaa]', b: [{ c: 'y…[+9, full:bbbbbbbbbbbbbbbb]' }, 'ok'] };
  assert.deepEqual([...collectRefs(v)].sort(), ['aaaaaaaaaaaaaaaa', 'bbbbbbbbbbbbbbbb']);
  assert.deepEqual(restoreFull(v, { aaaaaaaaaaaaaaaa: 'FULL-A' }), { a: 'FULL-A', b: [{ c: 'y…[+9, full:bbbbbbbbbbbbbbbb]' }, 'ok'] });
});
