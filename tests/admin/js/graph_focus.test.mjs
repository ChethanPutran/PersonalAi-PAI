import test from 'node:test';
import assert from 'node:assert/strict';
import { reach, adjacency, computeDisabled, toggleBranch, branchEffect, sharedKept, highlightSets } from '../../../src/pai/api/admin/static/js/graph_focus.js';

// a -> b -> d -> f
// a -> c -> d          (d is shared by b and c)
// c -> e
const vg = { nodes: ['a', 'b', 'c', 'd', 'e', 'f'].map((id) => ({ id })),
  edges: [['a', 'b'], ['a', 'c'], ['b', 'd'], ['c', 'd'], ['c', 'e'], ['d', 'f']].map(([source, target]) => ({ source, target })) };
const E0 = { offDown: new Set(), offUp: new Set() };
const sorted = (s) => [...s].sort();

test('downstream and upstream reach', () => {
  const adj = adjacency(vg.edges);
  assert.deepEqual(sorted(reach(adj, 'b', 'down')), ['d', 'f']);
  assert.deepEqual(sorted(reach(adj, 'd', 'up')), ['a', 'b', 'c']);
  assert.deepEqual(sorted(reach(adj, 'f', 'down')), []);
});

test('disabling downstream keeps shared nodes enabled until their other parent is off too', () => {
  const s1 = toggleBranch(vg, E0, 'b', 'down', true);
  assert.deepEqual(sorted(computeDisabled(vg, s1.offDown, s1.offUp)), ['b']);       // d is also fed by c: stays; f stays with it
  const s2 = toggleBranch(vg, s1, 'c', 'down', true);
  assert.deepEqual(sorted(computeDisabled(vg, s2.offDown, s2.offUp)), ['b', 'c', 'd', 'e', 'f']);   // now d (and f) go off
});

test('disabling a branch with no sharing switches off all of it; enabling brings it back', () => {
  const s = toggleBranch(vg, E0, 'e', 'down', true);
  assert.deepEqual(sorted(computeDisabled(vg, s.offDown, s.offUp)), ['e']);
  const s2 = toggleBranch(vg, E0, 'd', 'down', true);
  assert.deepEqual(sorted(computeDisabled(vg, s2.offDown, s2.offUp)), ['d', 'f']);
  const back = toggleBranch(vg, s2, 'd', 'down', false);
  assert.deepEqual(sorted(computeDisabled(vg, back.offDown, back.offUp)), []);
});

test('disabling upstream: an ancestor goes off only when everything it feeds is off', () => {
  const s = toggleBranch(vg, E0, 'f', 'up', true);
  // f off; d feeds only f -> off; b feeds only d -> off; c still feeds e -> stays; a feeds b and c -> stays
  assert.deepEqual(sorted(computeDisabled(vg, s.offDown, s.offUp)), ['b', 'd', 'f']);
  const s2 = toggleBranch(vg, s, 'e', 'up', true);
  assert.deepEqual(sorted(computeDisabled(vg, s2.offDown, s2.offUp)), ['a', 'b', 'c', 'd', 'e', 'f']);
});

test('enabling a branch clears switches on everything inside it', () => {
  let s = toggleBranch(vg, E0, 'b', 'down', true); s = toggleBranch(vg, s, 'd', 'down', true);
  s = toggleBranch(vg, s, 'b', 'down', false);
  assert.equal(s.offDown.size, 0);
});

test('branchEffect counts what a click will change; sharedKept names the survivors', () => {
  assert.deepEqual(branchEffect(vg, E0, 'd', 'down'), { isOff: false, count: 2 });
  const s = toggleBranch(vg, E0, 'b', 'down', true);
  assert.deepEqual(branchEffect(vg, s, 'b', 'down'), { isOff: true, count: 1 });
  assert.deepEqual(sharedKept(vg, 'b', 'down', computeDisabled(vg, s.offDown, s.offUp)).sort(), ['d', 'f']);
});

test('highlight sets: nodes, the edges between them, and which side each node is on', () => {
  const h = highlightSets(vg, 'd', { down: true, up: true });
  assert.deepEqual(sorted(h.nodes), ['a', 'b', 'c', 'd', 'f']);
  assert.ok(h.edges.has('b>d') && h.edges.has('d>f') && h.edges.has('a>b') && !h.edges.has('c>e'));
  assert.equal(h.kinds.get('f'), 'down'); assert.equal(h.kinds.get('a'), 'up');
  assert.equal(highlightSets(vg, null, { down: true }).nodes.size, 0);
});

test('cycles and unknown ids do not hang or throw', () => {
  const cyc = { nodes: [{ id: 'x' }, { id: 'y' }], edges: [{ source: 'x', target: 'y' }, { source: 'y', target: 'x' }] };
  assert.deepEqual(sorted(reach(adjacency(cyc.edges), 'x', 'down')), ['y']);
  assert.ok(computeDisabled(cyc, new Set(['x']), new Set()).has('x'));
  assert.equal(computeDisabled(vg, new Set(['nope']), new Set()).size, 0);
  assert.equal(computeDisabled(null).size, 0);
});
