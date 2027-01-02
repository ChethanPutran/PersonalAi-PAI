# Admin Graphs Drawn Top-Down

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-API-010 |
| Title | The admin panel's graphs (Graph tab, Live DAGs) drawn top-down with compact two-line cards |
| Module | [09 API and server](README.md) |
| Status | Approved |
| Implementation status | Implemented (node tests; checked in headless Chrome against a demo backend) |
| Created / Updated | 2027-01-02 / 2027-01-02 |
| Version | 1.0 |
| Related | [admin_panel.md](admin_panel.md) (PAI-API-003), [failure_analysis.md](../07_observability/failure_analysis.md) (causal graph), quiet-look design "PAI quiet look: Mac-grade mockup", frame "Request graph and diagnosis · admin" |
| Implementation references | `static/js/layout.js` (`layoutDag` `direction`, `gutter`), `static/js/graph_node.js` (`nodeCard`, `arrowDefs`), `static/js/views/graph.js`, `static/js/views/dags.js`, `static/js/causal_graph.js` (`levelLabels` `y`), `css/views.css`, `css/quiet.css` |

## 2. Problem Statement

The quiet-look design draws a request as a compact tree: the request at the top, a row per level, parallel steps side
by side, curved edges from the bottom of a node into the top of the next, and the path from the root cause to the
failure in red. The admin panel drew the same graphs as a long horizontal strip. One shared layout (`layoutDag`) put
each layer in a column moving right with flat S-curves between the sides of 196x76 three-line cards, and the Graph tab's
time-based levels (#176: a sibling that started after another ended goes one level further) added a column per sequential
step.

## 3. Goals and Non-Goals

### Goals
- Both graphs (Graph tab, Live DAGs) top-down by default, from the one shared layout.
- Compact two-line cards (name and time; what it ran on and its status), the same in both views.
- Arrowheads on edges; the cause path in red in the quiet look (amber in the HUD look, as before).
- Keep everything the views already do: time-based levels with `L<n>` and `+offset` labels, crossing reduction,
  pan/zoom/fit, full screen, upstream/downstream explore, the minimap, live status updates.

### Non-Goals
- Changing what the graph contains (builder, filters, diagnosis) or the server.
- Wrapping very wide rows; a toggle between directions in the UI (the layout keeps `direction: 'right'` for one).

## 4. Current Implementation (before)

`layoutDag(nodes, edges, {constraints})`: longest-path layers, two barycenter sweeps, layers as columns
(`x = PAD + layer * (NODE_W + 64)`), edges `M right-middle C ... left-middle`. Each view built its own 196x76 card
(title, subtitle, status line, duration). `levelLabels` returned `x` only and the Graph tab drew vertical level lines.

## 5. Proposed Design

- **`layoutDag(..., {direction = 'down', gutter = 0})`**: layers are rows (`y = PAD + layer * (NODE_H + 60)`), each row
  centred on the widest, siblings 28 px apart; edges `M bottom-centre C (x1, y1+dy) (x2, y2-dy) top-centre` with
  `dy = max(24, half the gap)`. `direction: 'right'` is the old layout with the new node size. `gutter` shifts the
  drawing right to leave room for level labels. The result carries `direction`.
- **`NODE_W x NODE_H` = 184 x 58.**
- **`graph_node.js`**: `nodeCard({title, sub, status, duration})` returns the parts and the elements a live view updates;
  text is cut to leave room for the right-aligned time/status on the same line (`fitChars`, estimated widths on the wide
  side). `arrowDefs()` gives the two markers; CSS chooses (`.edge` / `.edge.hot`).
- **Graph tab**: level labels in a 64 px gutter (`L2`, `+1.2 s`), a dashed line between rows; the time constraints are
  unchanged, so sequential siblings now stack downwards. The kind is added to the status only when line 2 does not
  already show it.
- **Live DAGs**: the same card, sized for the longest status and time it will show; status and time fill in live.

### Security and Reliability
Presentation only: no data, route or permission changes. Text still goes through `textContent` (`dom.js`).

## 6. Design Alternatives

- **A graph library (dagre, ELK)**: better edge routing, but a dependency in a panel that vendors only xterm.js and
  builds everything else itself; the existing layout needed only a direction.
- **Dropping the time-based levels** (so sequential siblings sit side by side as in the mockup): loses "when did it
  run", asked for in #176. Kept; a request that is a chain draws as a column.

## 7. Implementation Plan

1. Direction and gutter in `layoutDag`, tests. 2. Shared card and arrows. 3. Both views and CSS. 4. Check in a browser.

## 8. Implementation Status

Implemented. `node --test tests/admin/js/` passes. Checked in headless Chrome against a throwaway backend with demo
data: Graph tab (chain and failed requests) and Live DAGs (a fan-out of two parallel rounds).

## 9. Testing and Validation

- `tests/admin/js/layout.test.mjs`: default is down; edges leave the bottom centre and enter the top centre; parallel
  steps share a row; no overlap; a parent is centred over its children; the gutter shifts the drawing; the right
  direction keeps its old guarantees.
- `tests/admin/js/graph_node.test.mjs`: two lines, text cut before right-aligned text, both arrow markers.
- `tests/admin/js/causal_graph.test.mjs`: level labels (now with `y`).

## 10. Known Limitations and Future Work

- A request with many parallel steps makes one very wide row (no wrapping yet).
- Most requests are chains (request, route, resolve, step ...), so they draw as one tall column; the mockup's wide tree
  came from a plan node with several children.
- Text widths are estimated, not measured; a very wide font could still touch the right-aligned text.

## 11. Change History

| Date | Version | Change |
|---|---|---|
| 2027-01-02 | 1.0 | First version: top-down layout, shared two-line card, arrowheads, red cause path in the quiet look. |

## 12. References

- PR #176 (time-based levels), `design_docs/07_observability/failure_analysis.md`.
