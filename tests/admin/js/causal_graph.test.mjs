import test from 'node:test';
import assert from 'node:assert/strict';
import { visibleGraph, layoutInput, nodeClass, nodeLabel, edgeClass, hotPath, summarize, DEFAULT_KINDS } from '../../../src/pai/api/admin/static/js/causal_graph.js';

const n = (id, kind, extra = {}) => ({ id, kind, name: id, status: 'ok', attributes: {}, ...extra });
const e = (source, target, type = 'TRIGGERED', evidence = 'verified_dependency') => ({ source, target, type, evidence });
const G = { nodes: [n('goal', 'goal'), n('op1', 'operation'), n('task:t1', 'task'), n('op2', 'operation'), n('task:t2', 'task', { status: 'failed' }), n('obs', 'observation')],
  edges: [e('goal', 'op1'), e('op1', 'task:t1'), e('task:t1', 'op2'), e('op2', 'task:t2'), e('task:t1', 'task:t2', 'DEPENDS_ON'), e('op2', 'obs', 'PRODUCED')] };

test('default view shows goal, task and decision, and bridges the hidden spans', () => {
  const v = visibleGraph(G, DEFAULT_KINDS);
  assert.deepEqual(v.nodes.map((x) => x.id), ['goal', 'task:t1', 'task:t2']);
  const goalToT1 = v.edges.find((x) => x.source === 'goal' && x.target === 'task:t1');
  assert.ok(goalToT1 && goalToT1.via === true);                       // joined through op1
  assert.ok(v.edges.find((x) => x.source === 'task:t1' && x.target === 'task:t2' && x.type === 'DEPENDS_ON' && !x.via));
});

test('showing everything keeps every real edge and bridges nothing', () => {
  const v = visibleGraph(G, ['goal', 'task', 'decision', 'operation', 'observation']);
  assert.equal(v.nodes.length, 6); assert.equal(v.edges.length, G.edges.length); assert.ok(v.edges.every((x) => !x.via));
});

test('cycles and empty input do not loop or throw', () => {
  const cyc = { nodes: [n('a', 'task'), n('x', 'operation'), n('y', 'operation')], edges: [e('a', 'x'), e('x', 'y'), e('y', 'x')] };
  assert.deepEqual(visibleGraph(cyc, ['task']).edges, []);
  assert.deepEqual(visibleGraph(null), { nodes: [], edges: [] });
});

test('layout input is keyed by spec_id and the style helpers read status, kind and evidence', () => {
  assert.equal(layoutInput(visibleGraph(G)).nodes[0].spec_id, 'goal');
  assert.equal(nodeClass(n('t', 'task', { status: 'failed' })), 'failed');
  assert.equal(nodeClass(n('t', 'task', { status: 'skipped' })), 'skipped');
  assert.equal(nodeClass(n('t', 'task', { status: 'unfinished' })), 'running');
  assert.equal(nodeClass(n('g', 'goal')), 'info'); assert.equal(nodeClass(n('t', 'task')), 'completed');
  assert.deepEqual(nodeLabel(n('task:t9', 'task', { attributes: { capability: 'files.write' } })), ['t9', 'files.write']);
  assert.match(edgeClass({ type: 'TRIGGERED', evidence: 'temporal' }), /dead/); assert.match(edgeClass({ via: true }), /dead/);
  assert.match(edgeClass({ type: 'DEPENDS_ON', evidence: 'verified_dependency' }, true), /l1 hot/); assert.doesNotMatch(edgeClass({ type: 'TRIGGERED' }), /dead/);
});

test('hot path and summary', () => {
  const p = hotPath(['task:a', 'task:b', 'task:c']);
  assert.ok(p.ids.has('task:b')); assert.ok(p.edges.has('task:a>task:b') && p.edges.has('task:b>task:c')); assert.equal(hotPath(null).ids.size, 0);
  assert.deepEqual(summarize(G), { kinds: { goal: 1, operation: 2, task: 2, observation: 1 }, status: { ok: 5, failed: 1 } });
});

test('each step keeps its nearest parent only: no root edge on a step that already has a dependency', () => {
  const g = { nodes: [n('goal', 'goal'), n('dag', 'operation'), n('task:t1', 'task'), n('task:t2', 'task'), n('task:t3', 'task')],
    edges: [e('goal', 'dag'), e('dag', 'task:t1'), e('dag', 'task:t2'), e('dag', 'task:t3'),
      e('task:t1', 'task:t2', 'DEPENDS_ON'), e('task:t2', 'task:t3', 'DEPENDS_ON')] };
  const v = visibleGraph(g, DEFAULT_KINDS);
  assert.deepEqual(v.edges.map((x) => `${x.source}>${x.target}`).sort(), ['goal>task:t1', 'task:t1>task:t2', 'task:t2>task:t3']);
});

test('time constraints: parallel siblings share a level, a later sibling goes one level down', async () => {
  const { timeConstraints, levelLabels } = await import('../../../src/pai/api/admin/static/js/causal_graph.js');
  const { layoutDag } = await import('../../../src/pai/api/admin/static/js/layout.js');
  const t = (id, start, ms, status = 'ok') => n(id, 'task', { started_at: start, duration_ms: ms, status });
  // root -> a, b (run together, 0..2s), root -> c (starts at 3s, after both ended), root -> d (running, starts at 3.4s: overlaps c)
  const vg = { nodes: [n('root', 'goal', { started_at: 0, duration_ms: 9000 }), t('a', 0.1, 1900), t('b', 0.2, 1800), t('c', 3, 500), t('d', 3.4, null, 'unfinished')],
    edges: ['a', 'b', 'c', 'd'].map((x) => e('root', x)) };
  const pairs = timeConstraints(vg).map((p) => `${p.source}>${p.target}`).sort();
  assert.deepEqual(pairs, ['a>c', 'a>d', 'b>c', 'b>d']);   // d overlaps c (c ends 3.5): same wave
  const input = { nodes: vg.nodes.map((x) => ({ ...x, spec_id: x.id })), edges: vg.edges };
  const lay = layoutDag(input.nodes, input.edges, { constraints: timeConstraints(vg) });
  const L = (id) => lay.positions[id].layer;
  assert.equal(L('root'), 0); assert.equal(L('a'), 1); assert.equal(L('b'), 1); assert.equal(L('c'), 2); assert.equal(L('d'), 2);
  const labels = levelLabels(vg, lay.positions);
  assert.deepEqual(labels.map((x) => [x.layer, x.count, x.offset_ms]), [[0, 1, 0], [1, 2, 100], [2, 2, 3000]]);
});

test('without timing the layout is unchanged, and constraints never draw edges', async () => {
  const { timeConstraints } = await import('../../../src/pai/api/admin/static/js/causal_graph.js');
  const { layoutDag } = await import('../../../src/pai/api/admin/static/js/layout.js');
  assert.deepEqual(timeConstraints({ nodes: [n('a', 'task'), n('b', 'task')], edges: [] }), []);
  assert.deepEqual(timeConstraints(null), []);
  const lay = layoutDag([{ spec_id: 'a' }, { spec_id: 'b' }], [], { constraints: [{ source: 'a', target: 'b' }] });
  assert.equal(lay.positions.b.layer, 1); assert.equal(lay.edges.length, 0);
});

test('side effects are dimmed data on the node, can be hidden and never move a real step to a later level', async () => {
  const { isSideEffect, timeConstraints } = await import('../../../src/pai/api/admin/static/js/causal_graph.js');
  const n = (id, t, d, side) => ({ id, kind: 'task', status: 'ok', started_at: t, duration_ms: d, attributes: side ? { side_effect: true } : {} });
  const g = { nodes: [n('r', 0, 10), n('a', 1, 1000), n('pub', 1.2, 10, true), n('b', 3, 1000)],
    edges: ['a', 'pub', 'b'].map((t) => ({ source: 'r', target: t, type: 'TRIGGERED', evidence: 'verified_dependency' })) };
  assert.equal(isSideEffect(g.nodes[2]), true);
  assert.deepEqual(visibleGraph(g, ['task'], { sideEffects: false }).nodes.map((x) => x.id), ['r', 'a', 'b']);
  assert.equal(visibleGraph(g, ['task']).nodes.length, 4);
  assert.deepEqual(timeConstraints(visibleGraph(g, ['task'])).map((c) => `${c.source}>${c.target}`), ['a>b']);
});
