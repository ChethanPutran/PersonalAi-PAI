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
