// Click-to-sort for every admin data table (ISS-0382). The pure part (reading a cell's text as a number, a duration, a
// size, a time or plain text, and ordering row groups) is node-tested; `enableTableSorting` wires it to the DOM: every
// `table.data` that appears under the view gets sort buttons in its column headers (click or Enter/Space: ascending,
// again: descending; `aria-sort` on the header), and the chosen order is re-applied when a view repaints its table
// (polling views replace the whole table), so the sort survives refreshes. Nothing here filters or fetches.

const MONTHS = { jan: 0, feb: 1, mar: 2, apr: 3, may: 4, jun: 5, jul: 6, aug: 7, sep: 8, oct: 9, nov: 10, dec: 11 };
const UNIT = {
  ms: 0.001, s: 1, sec: 1, secs: 1, min: 60, mins: 60, m: 60, h: 3600, hr: 3600, hrs: 3600, d: 86400, day: 86400, days: 86400,
  b: 1, kb: 1024, kib: 1024, mb: 1024 ** 2, mib: 1024 ** 2, gb: 1024 ** 3, gib: 1024 ** 3, tb: 1024 ** 4,
};
const EMPTY = new Set(['', '—', '-', '–', 'n/a', 'none', 'never', 'unknown']);

/** The value a cell sorts by: `{ kind: 'empty' | 'num' | 'text', v }`. Times become epoch milliseconds, durations
 *  seconds and sizes bytes, so "2 min" sorts after "45 s" and "1.2 GB" after "800 MB". `now` is for "Today 21:14". */
export function sortValue(raw, now = new Date()) {
  const text = String(raw ?? '').replace(/\s+/g, ' ').trim();
  if (EMPTY.has(text.toLowerCase())) return { kind: 'empty', v: 0 };
  const t = timeValue(text, now);
  if (t != null) return { kind: 'num', v: t };
  // A plain amount: "1,284", "-3", "$4.20", "42%", "1.2 s", "800 MB" (the whole cell; "12 items" stays text and is
  // still ordered by its number through the numeric text compare).
  const m = /^([-+]?)[$€£]?\s*(\d[\d,]*(?:\.\d+)?|\.\d+)\s*(%|[a-z]+)?$/i.exec(text);
  if (m && (m[3] == null || m[3] === '%' || UNIT[m[3].toLowerCase()] != null)) {
    const n = Number(m[2].replace(/,/g, '')) * (m[1] === '-' ? -1 : 1);
    const unit = m[3] && m[3] !== '%' ? UNIT[m[3].toLowerCase()] : 1;
    if (Number.isFinite(n)) return { kind: 'num', v: n * unit };
  }
  return { kind: 'text', v: text.toLowerCase() };
}

function timeValue(text, now) {
  const day = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
  let m = /^(today|yesterday) (\d{1,2}):(\d{2})(?::(\d{2}))?$/i.exec(text);
  if (m) {
    const d = day(now); if (m[1].toLowerCase() === 'yesterday') d.setDate(d.getDate() - 1);
    d.setHours(Number(m[2]), Number(m[3]), Number(m[4] || 0)); return d.getTime();
  }
  m = /^(\d{1,2}) ([a-z]{3}) (\d{1,2}):(\d{2})(?::(\d{2}))?$/i.exec(text);                       // "12 Dec 09:15"
  if (m && MONTHS[m[2].toLowerCase()] != null) return new Date(now.getFullYear(), MONTHS[m[2].toLowerCase()], Number(m[1]), Number(m[3]), Number(m[4]), Number(m[5] || 0)).getTime();
  m = /^(\d{2})-(\d{2}) (\d{1,2}):(\d{2}):(\d{2})$/.exec(text);                                      // fmtWhen: "12-16 19:42:10"
  if (m) return new Date(now.getFullYear(), Number(m[1]) - 1, Number(m[2]), Number(m[3]), Number(m[4]), Number(m[5])).getTime();
  m = /^(\d{1,2}):(\d{2}):(\d{2})$/.exec(text);                                                      // fmtWhen today: "19:42:10"
  if (m) { const d = day(now); d.setHours(Number(m[1]), Number(m[2]), Number(m[3])); return d.getTime(); }
  m = /^(\d+(?:\.\d+)?) ?(s|sec|secs|m|min|mins|h|hr|hrs|d|day|days) ago$/i.exec(text);              // "5 min ago"
  if (m) return now.getTime() - Number(m[1]) * UNIT[m[2].toLowerCase()] * 1000;
  if (/^just now$/i.test(text)) return now.getTime();
  if (/^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(z|[+-]\d{2}:?\d{2})?)?$/i.test(text)) { const ms = Date.parse(text.replace(' ', 'T')); if (!Number.isNaN(ms)) return ms; }
  return null;
}

/** Compare two sort values: numbers before text, empty cells always last whatever the direction. */
export function compareValues(a, b, dir = 1) {
  if (a.kind === 'empty' || b.kind === 'empty') return a.kind === b.kind ? 0 : a.kind === 'empty' ? 1 : -1;
  if (a.kind !== b.kind) return (a.kind === 'num' ? -1 : 1) * dir;
  if (a.kind === 'num') return (a.v - b.v) * dir;
  return a.v.localeCompare(b.v, undefined, { numeric: true, sensitivity: 'base' }) * dir;
}

/** Order row groups (`{ key: cellText, ... }`) by `key`; stable, so equal keys keep the view's own order. */
export function sortGroups(groups, dir = 1, now = new Date()) {
  return groups.map((g, i) => ({ g, i, s: sortValue(g.key, now) }))
    .sort((x, y) => compareValues(x.s, y.s, dir) || x.i - y.i)
    .map((x) => x.g);
}

/** The next state when a header is activated: a new column starts ascending, the same column flips. */
export function nextSort(state, col) {
  return state && state.col === col ? { col, dir: -state.dir } : { col, dir: 1 };
}

// ------------------------------------------------------------------ DOM wiring

const memory = new Map();                // table signature -> { col, dir }: survives a view repainting its table
const SKIP = 'data-nosort';

/** A table's identity across repaints: its id, else its header texts. */
function signature(table) {
  const heads = [...table.tHead?.rows[0]?.cells || []].map((c) => c.dataset.sortLabel || c.textContent.trim()).join('|');
  return `${location.hash.split('/')[1] || ''}::${table.id || ''}::${heads}`;
}

/** Body rows grouped so a detail row (one cell spanning the table, or class `detail`) moves with the row above it. */
function rowGroups(tbody, cols) {
  const groups = [];
  for (const tr of [...tbody.rows]) {
    const attached = tr.classList.contains('detail') || tr.classList.contains('expand') || (tr.cells.length === 1 && tr.cells[0].colSpan >= cols && cols > 1);
    if (attached && groups.length) groups[groups.length - 1].rows.push(tr);
    else groups.push({ rows: [tr] });
  }
  return groups;
}

function cellKey(tr, col) {
  let i = 0;
  for (const c of tr.cells) {
    if (i === col) return c.dataset.sort ?? c.textContent;
    i += c.colSpan || 1;
    if (i > col) return '';
  }
  return '';
}

function sortable(table) {
  if (table.hasAttribute(SKIP) || !table.tHead || !table.tBodies[0]) return false;
  const heads = [...table.tHead.rows[0]?.cells || []];
  if (heads.length < 2) return false;
  return !heads.some((th) => th.querySelector('button, input, select, a'));     // a table with its own header controls
}

function applySort(table, state) {
  const tbody = table.tBodies[0]; const cols = table.tHead.rows[0].cells.length;
  const groups = rowGroups(tbody, cols).map((g) => ({ ...g, key: cellKey(g.rows[0], state.col) }));
  const sorted = sortGroups(groups, state.dir);
  const frag = document.createDocumentFragment();
  sorted.forEach((g) => g.rows.forEach((r) => frag.append(r)));
  tbody.append(frag);
}

function paintHeads(table, state) {
  [...table.tHead.rows[0].cells].forEach((th, i) => {
    if (th.dataset.sortable !== '1') return;
    th.setAttribute('aria-sort', state && state.col === i ? (state.dir === 1 ? 'ascending' : 'descending') : 'none');
    const mark = th.querySelector('.sort-mark'); if (mark) mark.textContent = state && state.col === i ? (state.dir === 1 ? '▲' : '▼') : '';
  });
}

/** Columns of buttons (Actions, Details) have nothing to order by. */
export function sortableLabel(label) {
  return !/^(actions|details)?$/i.test(String(label ?? '').trim());
}

function wire(table) {
  if (table.dataset.sortWired === '1' || !sortable(table)) return;
  table.dataset.sortWired = '1';
  const sig = signature(table);
  [...table.tHead.rows[0].cells].forEach((th, i) => {
    const label = th.textContent.trim();
    if (!sortableLabel(label) || th.hasAttribute(SKIP)) return;
    th.dataset.sortable = '1'; th.dataset.sortLabel = label;
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'th-sort'; b.title = `Sort by ${label}`;
    while (th.firstChild) b.append(th.firstChild);
    const mark = document.createElement('span'); mark.className = 'sort-mark'; mark.setAttribute('aria-hidden', 'true'); b.append(mark);
    b.addEventListener('click', () => {
      const state = nextSort(memory.get(sig), i); memory.set(sig, state);
      applySort(table, state); paintHeads(table, state);
    });
    th.append(b);
  });
  const state = memory.get(sig);
  if (state) applySort(table, state);
  paintHeads(table, state);
}

/** Watch `root` (the view container) and make every data table in it sortable; returns a stop function. */
export function enableTableSorting(root) {
  const scan = () => root.querySelectorAll('table.data').forEach((t) => {
    if (t.dataset.sortWired === '1') {                       // the view appended new rows to a sorted table: keep the order
      const state = memory.get(signature(t)); if (state && t.tBodies[0]?.dataset.sortedRows !== String(t.tBodies[0].rows.length)) { applySort(t, state); t.tBodies[0].dataset.sortedRows = String(t.tBodies[0].rows.length); }
      return;
    }
    wire(t);
    if (t.tBodies[0]) t.tBodies[0].dataset.sortedRows = String(t.tBodies[0].rows.length);
  });
  let queued = false;
  const obs = new MutationObserver(() => { if (queued) return; queued = true; queueMicrotask(() => { queued = false; scan(); obs.takeRecords(); }); });
  obs.observe(root, { childList: true, subtree: true });
  scan();
  return () => obs.disconnect();
}
