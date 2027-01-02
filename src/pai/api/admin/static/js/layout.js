// Pure DAG layout (no DOM): layered, top -> bottom by default (left -> right on request), ordered to reduce edge crossings.
// Top-down is the admin panel's graph look (PAI-API-010): a row per layer, parallel steps side by side, edges as curves
// from the bottom of a node into the top of the next, compact two-line cards.
export const NODE_W = 184;
export const NODE_H = 58;
const GAP = { down: { across: 28, along: 60 }, right: { across: 24, along: 64 } };   // across = between siblings, along = between layers
const PAD = 40;

/** Layer = longest path from any source. Cycles (never expected) are cut defensively. */
export function assignLayers(nodes, edges) {
  const ids = new Set(nodes.map((n) => n.spec_id));
  const deps = new Map(nodes.map((n) => [n.spec_id, []]));
  for (const e of edges) if (ids.has(e.source) && ids.has(e.target) && e.source !== e.target) deps.get(e.target).push(e.source);
  const layer = new Map();
  const visiting = new Set();
  const depth = (id) => {
    if (layer.has(id)) return layer.get(id);
    if (visiting.has(id)) return 0;                      // cycle guard
    visiting.add(id);
    const d = deps.get(id).reduce((m, p) => Math.max(m, depth(p) + 1), 0);
    visiting.delete(id);
    layer.set(id, d);
    return d;
  };
  nodes.forEach((n) => depth(n.spec_id));
  return layer;
}

/** `constraints` are extra "must be on an earlier layer" pairs ({source, target}) used only to choose layers (e.g. time order):
 *  they are not drawn and do not affect the ordering inside a layer. `direction` is `down` (a row per layer, the default) or
 *  `right` (a column per layer). `gutter` is extra room before the first node across the layers (the level labels). */
export function layoutDag(nodes, edges, { constraints = [], direction = 'down', gutter = 0 } = {}) {
  if (!nodes.length) return { positions: {}, edges: [], width: 0, height: 0, direction };
  const down = direction !== 'right';
  const gap = down ? GAP.down : GAP.right;
  const layerOf = assignLayers(nodes, constraints.length ? [...edges, ...constraints] : edges);
  const layers = [];
  nodes.forEach((n) => { (layers[layerOf.get(n.spec_id)] ||= []).push(n.spec_id); });
  // A (never expected) cycle can leave a layer empty; compact so layer 0 always exists.
  for (let l = layers.length - 1; l >= 0; l--) if (!layers[l]) layers.splice(l, 1);

  const preds = new Map(nodes.map((n) => [n.spec_id, []]));
  edges.forEach((e) => { if (preds.has(e.target) && preds.has(e.source)) preds.get(e.target).push(e.source); });

  const order = new Map();                                // id -> index within layer
  layers[0].forEach((id, i) => order.set(id, i));
  for (let pass = 0; pass < 2; pass++) {                  // barycenter sweeps
    for (let l = 1; l < layers.length; l++) {
      const bary = (id) => {
        const p = preds.get(id).filter((x) => order.has(x));
        return p.length ? p.reduce((a, x) => a + order.get(x), 0) / p.length : order.get(id) ?? 0;
      };
      layers[l].sort((a, b) => bary(a) - bary(b) || a.localeCompare(b));
      layers[l].forEach((id, i) => order.set(id, i));
    }
  }

  // Size of a node across the layers (width when rows, height when columns) and along them.
  const across = down ? NODE_W : NODE_H; const along = down ? NODE_H : NODE_W;
  const widest = Math.max(...layers.map((l) => l.length));
  const span = widest * across + (widest - 1) * gap.across;         // the longest layer, across
  const positions = {};
  layers.forEach((ids, l) => {
    const size = ids.length * across + (ids.length - 1) * gap.across;
    const start = PAD + gutter + (span - size) / 2;                  // each layer centred on the longest one
    const at = PAD + l * (along + gap.along);
    ids.forEach((id, i) => {
      const a = start + i * (across + gap.across);
      positions[id] = down ? { x: a, y: at, w: NODE_W, h: NODE_H, layer: l } : { x: at, y: a, w: NODE_W, h: NODE_H, layer: l };
    });
  });

  const out = [];
  for (const e of edges) {
    const a = positions[e.source], b = positions[e.target];
    if (!a || !b) continue;
    if (down) {
      const x1 = a.x + a.w / 2, y1 = a.y + a.h, x2 = b.x + b.w / 2, y2 = b.y;
      const dy = Math.max(24, (y2 - y1) * 0.5);
      out.push({ source: e.source, target: e.target, d: `M${x1},${y1} C${x1},${y1 + dy} ${x2},${y2 - dy} ${x2},${y2}` });
    } else {
      const x1 = a.x + a.w, y1 = a.y + a.h / 2, x2 = b.x, y2 = b.y + b.h / 2;
      const dx = Math.max(40, (x2 - x1) * 0.5);
      out.push({ source: e.source, target: e.target, d: `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}` });
    }
  }
  const lengthAlong = PAD * 2 + layers.length * along + (layers.length - 1) * gap.along;
  const lengthAcross = PAD * 2 + gutter + span;
  return { positions, edges: out, width: down ? lengthAcross : lengthAlong, height: down ? lengthAlong : lengthAcross, direction: down ? 'down' : 'right' };
}

/** Edge look: flowing when it feeds a running node, green when satisfied, dim when dead. */
export function edgeState(sourceStatus, targetStatus) {
  if (targetStatus === 'skipped' || targetStatus === 'cancelled' && sourceStatus !== 'completed') return 'dead';
  if (sourceStatus === 'completed' && targetStatus === 'running') return 'active';
  if (sourceStatus === 'completed') return 'done';
  if (sourceStatus === 'running') return 'active';
  if (['failed', 'cancelled', 'skipped'].includes(sourceStatus)) return 'dead';
  return 'idle';
}
