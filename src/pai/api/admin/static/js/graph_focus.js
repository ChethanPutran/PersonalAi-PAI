// Pure logic (no DOM) for exploring the causal graph: which nodes are upstream / downstream of one node, and which nodes
// are DISABLED (dimmed) when the user switches a whole branch off. Works on the VISIBLE graph ({nodes, edges}, edges point
// cause -> effect), so what you see is what is traversed.
//
// Disable rule: switching off the downstream of N disables N and every node below it that has no other source of input,
// i.e. all of whose parents are disabled. A node shared with a branch that is still enabled stays enabled; as soon as its
// other parents are disabled as well, it goes off too. Upstream is the mirror image (children instead of parents).

export function adjacency(edges = []) {
  const out = new Map(); const inn = new Map();
  for (const e of edges) {
    if (e.source === e.target) continue;
    if (!out.has(e.source)) out.set(e.source, new Set()); out.get(e.source).add(e.target);
    if (!inn.has(e.target)) inn.set(e.target, new Set()); inn.get(e.target).add(e.source);
  }
  return { out, inn };
}

/** Every node reachable from `id` following edges forwards ('down') or backwards ('up'). Cycle-safe; excludes `id`. */
export function reach(adj, id, dir) {
  const next = dir === 'up' ? adj.inn : adj.out;
  const seen = new Set(); const stack = [id];
  while (stack.length) for (const n of next.get(stack.pop()) || []) if (n !== id && !seen.has(n)) { seen.add(n); stack.push(n); }
  return seen;
}

/** The disabled node ids, given the nodes whose downstream / upstream the user switched off. */
export function computeDisabled(vg, offDown = new Set(), offUp = new Set()) {
  const ids = new Set((vg?.nodes || []).map((n) => n.id));
  const adj = adjacency(vg?.edges);
  const roots = [...offDown].filter((id) => ids.has(id)); const upRoots = [...offUp].filter((id) => ids.has(id));
  const disabled = new Set([...roots, ...upRoots]);
  const below = new Set(); for (const r of roots) for (const d of reach(adj, r, 'down')) below.add(d);
  const above = new Set(); for (const r of upRoots) for (const a of reach(adj, r, 'up')) above.add(a);
  let changed = true;
  while (changed) {
    changed = false;
    for (const d of below) {
      if (disabled.has(d)) continue;
      const parents = adj.inn.get(d);
      if (parents && parents.size && [...parents].every((p) => disabled.has(p))) { disabled.add(d); changed = true; }
    }
    for (const a of above) {
      if (disabled.has(a)) continue;
      const kids = adj.out.get(a);
      if (kids && kids.size && [...kids].every((k) => disabled.has(k))) { disabled.add(a); changed = true; }
    }
  }
  return disabled;
}

/** Switch a branch off or on. Returns new {offDown, offUp} sets (the inputs are not changed).
 *  Enabling clears the switch on the node and on everything below (down) / above (up) it. */
export function toggleBranch(vg, state, id, dir, on) {
  const offDown = new Set(state.offDown); const offUp = new Set(state.offUp);
  const set = dir === 'up' ? offUp : offDown;
  if (on) { set.add(id); return { offDown, offUp }; }
  const adj = adjacency(vg?.edges);
  for (const x of [id, ...reach(adj, id, dir)]) { offDown.delete(x); offUp.delete(x); }
  return { offDown, offUp };
}

/** How many nodes a switch would change right now (for the button label). */
export function branchEffect(vg, state, id, dir) {
  const before = computeDisabled(vg, state.offDown, state.offUp);
  const isOff = (dir === 'up' ? state.offUp : state.offDown).has(id);
  const next = toggleBranch(vg, state, id, dir, !isOff);
  const after = computeDisabled(vg, next.offDown, next.offUp);
  let n = 0; for (const x of after) if (!before.has(x)) n++; for (const x of before) if (!after.has(x)) n++;
  return { isOff, count: n };
}

/** Nodes kept enabled in the branch of `id` because something outside the disabled set still feeds them (or they feed it). */
export function sharedKept(vg, id, dir, disabled) {
  const adj = adjacency(vg?.edges);
  return [...reach(adj, id, dir)].filter((n) => !disabled.has(n));
}

/** Highlight sets for the anchor: {nodes, edges} where edges are "source>target" keys inside the set. */
export function highlightSets(vg, anchor, { down = false, up = false } = {}) {
  const adj = adjacency(vg?.edges); const nodes = new Set(); const kinds = new Map();
  if (!anchor) return { nodes, edges: new Set(), kinds };
  nodes.add(anchor);
  if (down) for (const n of reach(adj, anchor, 'down')) { nodes.add(n); kinds.set(n, 'down'); }
  if (up) for (const n of reach(adj, anchor, 'up')) { nodes.add(n); if (!kinds.has(n)) kinds.set(n, 'up'); }
  const edges = new Set();
  const inSide = (side) => { const s = new Set([anchor]); for (const n of reach(adj, anchor, side)) s.add(n); return s; };
  const downSet = down ? inSide('down') : new Set(); const upSet = up ? inSide('up') : new Set();
  for (const e of vg?.edges || []) {
    if ((downSet.has(e.source) && downSet.has(e.target)) || (upSet.has(e.source) && upSet.has(e.target))) edges.add(`${e.source}>${e.target}`);
  }
  return { nodes, edges, kinds };
}
