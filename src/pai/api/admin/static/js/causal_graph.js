// Pure logic (no DOM) for the Graph tab: which nodes to show, how to bridge the ones hidden, and how a node or an edge looks.
// Input is `GET /system/traces/{id}/graph`: {nodes: [{id, kind, name, status, started_at, duration_ms, error, attributes}],
// edges: [{source, target, type, evidence}], failures: [id], truncated, total_nodes, total_edges}. Edges point cause -> effect.

export const KINDS = ['goal', 'task', 'decision', 'operation', 'observation'];
export const DEFAULT_KINDS = ['goal', 'task', 'decision'];     // the rest is every traced span: many nodes, opt in
const BRIDGE_LIMIT = 4000;                                      // bridged edges kept at most (a pathological trace stays drawable)

/** Nodes of the chosen kinds. A hidden node is bridged: each visible cause is joined to each visible effect it reached
 *  only through hidden nodes, so hiding spans never cuts the picture in pieces. Bridged edges are flagged `via`. */
export function visibleGraph(graph, kinds = DEFAULT_KINDS) {
  const want = new Set(kinds);
  const nodes = (graph?.nodes || []).filter((n) => want.has(n.kind));
  const show = new Set(nodes.map((n) => n.id));
  const out = new Map();
  for (const e of graph?.edges || []) { if (!out.has(e.source)) out.set(e.source, []); out.get(e.source).push(e); }
  const seen = new Set(); const edges = [];
  const add = (source, target, type, evidence, via) => {
    const key = `${source}>${target}`;
    if (source === target || seen.has(key) || edges.length >= BRIDGE_LIMIT) return;
    seen.add(key); edges.push({ source, target, type, evidence, via });
  };
  for (const n of nodes) {
    // Walk from this visible node through hidden ones; stop at the first visible node on each path.
    const stack = (out.get(n.id) || []).map((e) => ({ e, via: false })); const visited = new Set([n.id]);
    while (stack.length) {
      const { e, via } = stack.pop();
      if (show.has(e.target)) { add(n.id, e.target, e.type, e.evidence, via); continue; }
      if (visited.has(e.target)) continue;
      visited.add(e.target);
      for (const next of out.get(e.target) || []) stack.push({ e: next, via: true });
    }
  }
  return { nodes, edges: reduceEdges(edges) };
}

/** Transitive reduction of the BRIDGED edges: drop A->B (via hidden spans) when B is also reachable from A through another visible node. Bridging joins the
 *  request to every step (through the hidden `dag.execute` span), so without this each step hangs off the root AND off
 *  its dependency. After it each node keeps only its nearest parents: a clean parent -> child structure. */
export function reduceEdges(edges) {
  const out = new Map();
  for (const e of edges) { if (!out.has(e.source)) out.set(e.source, []); out.get(e.source).push(e); }
  const reach = (start, skip) => {          // nodes reachable from `start` without using the edge `skip`
    const seen = new Set(); const stack = [start];
    while (stack.length) {
      const id = stack.pop();
      for (const e of out.get(id) || []) {
        if (e === skip || seen.has(e.target)) continue;
        seen.add(e.target); stack.push(e.target);
      }
    }
    return seen;
  };
  return edges.filter((e) => !e.via || !reach(e.source, e).has(e.target));   // real edges always stay
}

/** The shape `layoutDag` (layout.js) wants: nodes keyed by `spec_id`. */
export function layoutInput(vg) {
  return { nodes: vg.nodes.map((n) => ({ ...n, spec_id: n.id })), edges: vg.edges };
}

/** CSS class (the Live DAGs palette) for a node: its status, with a few kinds drawn apart. */
export function nodeClass(n) {
  if (n.status === 'failed') return 'failed';
  if (n.status === 'skipped') return 'skipped';
  if (n.status === 'unfinished') return 'running';
  if (n.kind === 'goal' || n.kind === 'decision') return 'info';
  return 'completed';
}

/** Two short lines for a node card: [title, subtitle]. */
export function nodeLabel(n) {
  const name = String(n.name || n.id || '');
  if (n.kind === 'task') return [String(n.id).replace(/^task:/, ''), n.attributes?.capability || name];
  if (n.kind === 'goal') return ['request', String(n.attributes?.goal || name)];
  return [name, n.kind];
}

/** Edge style: verified plan/call edges are solid, bridged or weaker ones dashed; the diagnosis path is `hot`. */
export function edgeClass(e, hot = false) {
  const cls = ['edge'];
  if (e.via || (e.evidence && e.evidence !== 'verified_dependency' && e.evidence !== 'verified_causal')) cls.push('dead');
  if (e.type === 'DEPENDS_ON') cls.push('l1');
  if (hot) cls.push('hot');
  return cls.join(' ');
}

/** Ids on the diagnosis path, and the edge keys between consecutive ones, to highlight. */
export function hotPath(path) {
  const ids = (path || []).map(String);
  return { ids: new Set(ids), edges: new Set(ids.slice(1).map((id, i) => `${ids[i]}>${id}`)) };
}

/** Counts per kind and per status, for the toolbar. */
export function summarize(graph) {
  const kinds = {}; const status = {};
  for (const n of graph?.nodes || []) { kinds[n.kind] = (kinds[n.kind] || 0) + 1; status[n.status] = (status[n.status] || 0) + 1; }
  return { kinds, status };
}
