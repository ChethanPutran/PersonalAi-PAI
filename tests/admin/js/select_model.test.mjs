// The admin dropdown's pure logic: moving between options, type-ahead and where the list is placed.
import test from 'node:test';
import assert from 'node:assert/strict';
import { step, edge, jump, typeahead, place, filterItems } from '../../../src/pai/api/admin/static/js/select_model.js';

const o = (...labels) => labels.map((l) => (l.startsWith('!') ? { label: l.slice(1), disabled: true } : { label: l }));

test('step skips disabled options and stops at the ends', () => {
  const opts = o('a', '!b', 'c');
  assert.equal(step(opts, 0, 1), 2);
  assert.equal(step(opts, 2, -1), 0);
  assert.equal(step(opts, 2, 1), 2);
  assert.equal(step(opts, 0, -1), 0);
  assert.equal(step(o('a', '!b', '!c'), 0, 1), 0);
});

test('edge and jump', () => {
  assert.equal(edge(o('!a', 'b', 'c', '!d'), 'first'), 1);
  assert.equal(edge(o('!a', 'b', 'c', '!d'), 'last'), 2);
  assert.equal(edge(o('!a'), 'first'), -1);
  assert.equal(edge([], 'last'), -1);
  const ten = o(...Array.from({ length: 10 }, (_, i) => `n${i}`));
  assert.equal(jump(ten, 0, 1), 5);
  assert.equal(jump(ten, 8, 1), 9);
  assert.equal(jump(ten, 3, -1), 0);
});

test('type-ahead matches a prefix, case-insensitively, and ignores disabled options', () => {
  const opts = o('Live only', 'Last hour', '!Last day', 'Last 24 hours', 'All retained');
  assert.equal(typeahead(opts, 'a', 0), 4);
  assert.equal(typeahead(opts, 'LAST', 0), 1);
  assert.equal(typeahead(opts, 'last 2', 0), 3);
  assert.equal(typeahead(opts, 'zzz', 0), -1);
  assert.equal(typeahead(opts, '', 0), -1);
});

test('one letter typed again cycles through the options that start with it', () => {
  const opts = o('Last hour', 'Live only', 'Last 24 hours');
  assert.equal(typeahead(opts, 'l', 0), 1);
  assert.equal(typeahead(opts, 'l', 1), 2);
  assert.equal(typeahead(opts, 'l', 2), 0);       // wraps
  assert.equal(typeahead(opts, 'll', 0), 1);      // "ll" = the same letter twice: next one
});

const vp = { w: 1280, h: 800 };
const rect = (left, top, width = 120, height = 32) => ({ left, top, width, height, bottom: top + height });

test('the list opens below the control when it fits, at least 160px wide', () => {
  const p = place({ rect: rect(300, 100), viewport: vp, popupH: 150 });
  assert.deepEqual([p.left, p.top, p.width, p.up], [300, 136, 160, false]);
});

test('near the bottom it opens above, with the height it needs', () => {
  const p = place({ rect: rect(300, 700), viewport: vp, popupH: 200 });
  assert.equal(p.up, true);
  assert.equal(p.top, 700 - 4 - 200);
});

test('a long list is capped and scrolls', () => {
  const p = place({ rect: rect(300, 100), viewport: vp, popupH: 900 });
  assert.equal(p.maxHeight, 320);
  const small = place({ rect: rect(300, 100), viewport: { w: 1280, h: 300 }, popupH: 900 });
  assert.ok(small.maxHeight >= 120 && small.maxHeight <= 320);
});

test('it never leaves the screen sideways', () => {
  const p = place({ rect: rect(1200, 100, 60), viewport: vp, popupH: 100 });
  assert.equal(p.left, 1280 - 160 - 8);
  assert.equal(place({ rect: rect(-50, 100), viewport: vp, popupH: 100 }).left, 8);
});

test('filterItems keeps items whose value or description contains the text, in their own order', () => {
  const items = [{ value: 'Qwen/Qwen3-32B-AWQ', label: '$0 in' }, { value: 'openai/gpt-5-nano', label: '128K ctx' }, { value: 'qwen3:32b', label: '' }];
  assert.deepEqual(filterItems(items, 'qwen').map((i) => i.value), ['Qwen/Qwen3-32B-AWQ', 'qwen3:32b']);
  assert.deepEqual(filterItems(items, '128k').map((i) => i.value), ['openai/gpt-5-nano']);
  assert.equal(filterItems(items, '  ').length, 3);
  assert.deepEqual(filterItems(items, 'zzz'), []);
  assert.notEqual(filterItems(items, ''), items);                       // a copy
});
