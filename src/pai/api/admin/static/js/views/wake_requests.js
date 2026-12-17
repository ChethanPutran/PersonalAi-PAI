// Wake-word requests: the phrases users asked for (web Settings -> Voice). Train each with openWakeWord, put
// `<id>.onnx` (and `.tflite`) in `voice.wake_word.custom_dir`, then mark the request done here (or rejected, with a note).
import { h, patchInto } from '../dom.js';
import { btn, statusChip, formDialog, errorState, pageHead, callout, emptyState } from '../ui.js';
import { api } from '../api.js';
import { fmtDateTime } from '../format.js';
import { icon } from '../icons.js';
import { isQuiet } from '../look.js';
import { avatarTone } from '../admin_quiet_model.js';

const LABEL = { open: 'open', done: 'done', rejected: 'rejected' };

export async function mount(container, ctx) {
  let state = { loading: true, error: null, items: [], filter: 'open' };
  const body = h('div', { class: 'card' });
  const quiet = isQuiet();
  const seg = h('div', { class: quiet ? 'seg q-seg' : 'seg', role: 'group', 'aria-label': 'Show' },
    ['open', 'all'].map((v) => h('button', { type: 'button', 'data-v': v, onclick: () => { state.filter = v; render(); } }, v === 'open' ? 'Open' : 'All')));
  container.append(h('div', { class: 'page' },
    pageHead('Wake-word requests', 'Phrases users asked for. Train a model with openWakeWord, add it, then mark the request done.',
      seg, btn('Refresh', { ic: 'refresh', onclick: () => load() })),
    callout('info', 'Put the trained model in ', h('code', {}, 'voice.wake_word.custom_dir'), ' (default ', h('code', {}, './data/wake_words'),
      ') as ', h('code', {}, '<id>.onnx'), ' (and ', h('code', {}, '<id>.tflite'), '), then press Done and enter that id. The word then appears in every user\'s list.'),
    body));

  const emailOf = (id) => ((ctx.adminData.get().data?.users || []).find((u) => u.id === id)?.email) || `${String(id).slice(0, 8)}…`;

  async function load() {
    state = { ...state, loading: true, error: null }; render();
    try { state = { ...state, loading: false, items: (await api('GET', '/admin/voice/wake-requests')).requests || [] }; }
    catch (e) { state = { ...state, loading: false, error: e }; }
    render();
  }

  function resolve(r, status) {
    const fields = [
      ...(status === 'done' ? [{ name: 'word_id', label: 'Model id', placeholder: 'e.g. hey_buddy',
        hint: 'The file name without its extension, as put in the wake-word folder.' }] : []),
      { name: 'note', label: status === 'done' ? 'Note to the user (optional)' : 'Why not (shown to the user)', placeholder: '' },
    ];
    formDialog({ title: `${status === 'done' ? 'Mark done' : 'Reject'}: “${r.phrase}”`, submitLabel: status === 'done' ? 'Mark done' : 'Reject', fields,
      onSubmit: async (v) => {
        const word_id = (v.word_id || '').trim();
        if (status === 'done' && !/^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$/.test(word_id)) throw new Error('Enter the model id (letters, digits, _ or -).');
        await api('POST', `/admin/voice/wake-requests/${r.id}/resolve`, { body: { status, note: (v.note || '').trim(), ...(status === 'done' ? { word_id } : {}) } });
        ctx.toast(status === 'done' ? 'Marked done' : 'Rejected', 'success');
        load();
      } });
  }

  function render() {
    for (const b of seg.children) b.setAttribute('aria-pressed', String(b.dataset.v === state.filter));
    patchInto(body, (el) => {
      if (state.loading && !state.items.length) { el.replaceChildren(h('div', { class: 'empty-inline' }, 'Loading…')); return; }
      if (state.error) { el.replaceChildren(errorState(state.error, load)); return; }
      const rows = state.items.filter((r) => state.filter === 'all' || r.status === 'open');
      if (!rows.length) {
        el.replaceChildren(emptyState(state.filter === 'open' ? 'No open requests' : 'No requests yet', 'Users ask for a wake word in Settings → Voice.', 'mic'));
        return;
      }
      el.replaceChildren(h('div', { class: 'table-wrap' }, h('table', { class: 'data', id: 'wake-requests-table' },
        h('thead', {}, h('tr', {}, ['Phrase', 'User', 'Requested', 'Status', 'Note', 'Action'].map((c) => h('th', { scope: 'col', class: quiet && c === 'Action' ? 'right' : null }, c)))),
        h('tbody', {}, rows.map((r) => h('tr', {},
          h('td', {}, quiet ? h('div', { class: 'q-cell' }, h('span', { class: `q-mark xs tone-${avatarTone(r.phrase)}`, 'aria-hidden': 'true' }, icon('mic')), h('strong', {}, r.phrase)) : h('strong', {}, r.phrase)),
          h('td', {}, emailOf(r.user_id)),
          h('td', {}, fmtDateTime(r.created_at * 1000)),
          h('td', {}, statusChip(r.status === 'done' ? 'completed' : r.status === 'rejected' ? 'failed' : quiet ? 'warn' : 'pending', LABEL[r.status] || r.status)),
          h('td', {}, [r.word_id ? h('code', {}, r.word_id) : null, r.word_id && r.note ? ' ' : null, r.note || null]),
          h('td', { class: quiet ? 'right' : null }, r.status === 'open'
            ? h('div', { class: quiet ? 'row-actions' : 'row' }, btn('Done', { size: 'sm', variant: 'primary', onclick: () => resolve(r, 'done') }), btn('Reject', { size: 'sm', onclick: () => resolve(r, 'rejected') }))
            : null)))))));
    });
  }
  load();
}
