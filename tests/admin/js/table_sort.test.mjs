// Click-to-sort for the admin data tables (ISS-0382): how a cell's text is read and how rows are ordered.
import test from 'node:test';
import assert from 'node:assert/strict';
import { sortValue, compareValues, sortGroups, nextSort, sortableLabel } from '../../../src/pai/api/admin/static/js/table_sort.js';

const NOW = new Date(2026, 11, 17, 12, 0, 0);
const order = (keys, dir = 1) => sortGroups(keys.map((key) => ({ key })), dir, NOW).map((g) => g.key);

test('amounts, durations and sizes sort as numbers', () => {
  assert.deepEqual(sortValue('1,284', NOW), { kind: 'num', v: 1284 });
  assert.deepEqual(sortValue('$4.20', NOW), { kind: 'num', v: 4.2 });
  assert.equal(sortValue('2 min', NOW).v, 120);
  assert.deepEqual(order(['2 min', '45 s', '1.2 s']), ['1.2 s', '45 s', '2 min']);
  assert.deepEqual(order(['1.2 GB', '800 MB', '12 KB']), ['12 KB', '800 MB', '1.2 GB']);
  assert.deepEqual(order(['10', '9', '100']), ['9', '10', '100']);
});

test('the console\'s time formats sort in time order', () => {
  assert.deepEqual(order(['Today 09:15', 'Yesterday 23:59', '12 Dec 08:00', 'just now', '5 min ago']),
    ['12 Dec 08:00', 'Yesterday 23:59', 'Today 09:15', '5 min ago', 'just now']);
  assert.deepEqual(order(['12-16 19:42:10', '11:00:00', '2026-12-15T10:00:00Z']), ['2026-12-15T10:00:00Z', '12-16 19:42:10', '11:00:00']);
});

test('empty cells stay last in both directions; text is case-blind and numeric-aware', () => {
  assert.deepEqual(order(['b', '—', 'A', 'never']), ['A', 'b', '—', 'never']);
  assert.deepEqual(order(['b', '—', 'A']).length, 3);
  assert.deepEqual(order(['b', '—', 'A'], -1), ['b', 'A', '—']);
  assert.deepEqual(order(['task 10', 'task 9']), ['task 9', 'task 10']);
  assert.ok(compareValues(sortValue('3'), sortValue('abc'), 1) < 0);
});

test('the sort is stable and the next state flips the same column', () => {
  const rows = [{ key: 'x', id: 1 }, { key: 'a', id: 2 }, { key: 'x', id: 3 }];
  assert.deepEqual(sortGroups(rows, 1, NOW).map((r) => r.id), [2, 1, 3]);
  assert.deepEqual(nextSort(undefined, 2), { col: 2, dir: 1 });
  assert.deepEqual(nextSort({ col: 2, dir: 1 }, 2), { col: 2, dir: -1 });
  assert.deepEqual(nextSort({ col: 2, dir: -1 }, 0), { col: 0, dir: 1 });
});

test('button columns are not offered as sort keys', () => {
  assert.equal(sortableLabel('Actions'), false);
  assert.equal(sortableLabel('Details'), false);
  assert.equal(sortableLabel(''), false);
  assert.equal(sortableLabel('Action'), true);   // the audit log's action name is data
  assert.equal(sortableLabel('Status'), true);
});
