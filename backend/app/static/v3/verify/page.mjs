// Schermata Verifica della console V3 (feature/audit-log-v3).
//
// Contratto del kit (shared/shell.mjs, fd4a736):
//   export function verify(view, ctx, query)
//   ctx.nav(path)                 navigazione, es. 'reports?report_id=ID'
//   ctx.fixture, ctx.scenario     dati e scenario della preview locale
//   ctx.save(report)              storico dimostrativo della scheda
// In più, per il backend reale la shell può passare:
//   ctx.api.get(path, {signal}) / ctx.api.post(path, body, {signal}) → {status, data}
//     (cookie di sessione e header X-CSRF-Token a carico del client comune)
//   ctx.onSessionExpired()        su 401
// Con ctx.api si usano solo le API autenticate (/api/v3/admin/events e /audits):
// un errore del backend resta visibile, mai sostituito dalle fixture. Senza ctx.api
// la pagina lavora sulle fixture del kit con shared/model.mjs, come la preview.
// Nessun innerHTML con dati: tutto il testo passa da textContent.

import { makeReport } from '../shared/model.mjs';
import {
  ANCHOR, VERDICT, applyPreselection, buildAuditBody, createState, demoEvents, describeError,
  eventsPath, gateFromDashboard, gateFromScenario, key, pad, pageInfo, runLabel, summaryText,
  toggle, validateFilters,
} from './model.mjs';

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value === false || value === null || value === undefined) continue;
    if (name.startsWith('on')) el.addEventListener(name.slice(2), value);
    else if (name === 'class') el.className = value;
    else if (value === true) el.setAttribute(name, '');
    else el.setAttribute(name, String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

const pill = (label, tone = '') => h('span', { class: `pill ${tone}`.trim() }, label);

/** Backend reale: API autenticate V3. */
function apiSource(ctx) {
  async function call(method, path, body) {
    try {
      const res = method === 'GET' ? await ctx.api.get(path) : await ctx.api.post(path, body);
      return { status: res.status ?? 200, data: res.data ?? res };
    } catch (error) {
      return { status: error?.status ?? 0, data: error?.data ?? null };
    }
  }
  return {
    listEvents: (state) => call('GET', eventsPath(state)),
    async gate() {
      const { status, data } = await call('GET', '/api/v3/admin/dashboard');
      return status === 200 ? gateFromDashboard(data) : 'unknown';
    },
    runAudit: (body) => call('POST', '/api/v3/admin/audits', body),
  };
}

/** Preview del kit: fixture e shared/model.mjs, storico nella sessione della scheda. */
function demoSource(ctx) {
  return {
    listEvents: async (state) => ({ status: 200, data: demoEvents(ctx.fixture, state) }),
    gate: async () => gateFromScenario(ctx.scenario),
    async runAudit(body) {
      if (ctx.scenario === 'pending') return { status: 409, data: { reason: 'anchoring_in_progress' } };
      const report = makeReport(ctx.fixture, body.selection, body.scope, ctx.scenario,
        crypto.randomUUID(), new Date().toISOString());
      ctx.save(report);
      return { status: 200, data: { report_id: report.report_id, report } };
    },
  };
}

export function verify(view, ctx, query = new URLSearchParams()) {
  const live = Boolean(ctx.api);
  const source = live ? apiSource(ctx) : demoSource(ctx);
  // Come nella pagina di base del kit, in preview senza parametro si parte dal blocco 1.
  const params = new URLSearchParams(query);
  if (!live && !params.get('block_id')) params.set('block_id', String(ctx.fixture.events[0]?.block_id ?? 1));
  const state = createState(params);
  const refs = {};
  const alive = () => view.isConnected;
  let listing = 0; // numero della richiesta elenco più recente

  const setMessage = (text) => { refs.msg.textContent = text ?? ''; };
  const renderCount = () => { refs.count.textContent = summaryText(state.selected); };

  function renderRun() {
    const blocked = state.gate === 'anchoring';
    refs.run.textContent = state.busy ? 'Verifica in corso…' : runLabel(state);
    refs.run.disabled = state.busy || blocked;
    refs.suspended.hidden = !blocked;
    refs.diag.hidden = state.mode !== 'diagnostic';
  }

  function renderTable() {
    const rows = state.items.map((item) => {
      const k = key(item.block_id, item.position);
      const anchor = ANCHOR[item.anchor_status] ?? { label: item.anchor_status ?? '—', tone: 'gray' };
      return h('tr', {},
        h('td', {}, h('input', {
          type: 'checkbox', class: 'log', value: k, checked: state.selected.has(k),
          'aria-label': `Seleziona evento ${item.event_id} del blocco ${pad(item.block_id)}, posizione ${item.position}`,
          onchange: (e) => { toggle(state, item, e.target.checked); state.unsaved = null; renderCount(); renderUnsaved(); },
        })),
        h('td', {}, item.event_id, h('br'), h('small', {}, `posizione ${item.position}`)),
        h('td', {}, `#${pad(item.block_id)}`),
        h('td', {}, item.action_type ?? '—', h('br'), h('small', {}, `dichiarato da ${item.declared_admin_id ?? '—'}`)),
        h('td', {}, item.source_id ?? '—', h('br'), h('small', {}, item.submission_id ?? '')),
        h('td', {}, pill(anchor.label, anchor.tone)));
    });
    if (!rows.length) {
      rows.push(h('tr', {}, h('td', { colspan: 6, class: 'muted' },
        state.loading ? 'Caricamento…' : 'Nessun log corrisponde ai filtri.')));
    }
    refs.tbody.replaceChildren(...rows);
    refs.pageInfo.textContent = pageInfo(state);
    refs.prev.disabled = state.loading || state.offset === 0;
    refs.next.disabled = state.loading || state.offset + state.items.length >= state.total;
    refs.table.setAttribute('aria-busy', String(state.loading));
  }

  function renderUnsaved() {
    const doc = state.unsaved;
    refs.unsaved.hidden = !doc;
    if (!doc) { refs.unsaved.replaceChildren(); return; }
    refs.unsaved.replaceChildren(
      h('div', { class: 'row' }, h('h2', {}, 'Esito non salvato'), pill('Da ripetere', 'wait')),
      h('p', { class: 'muted' }, 'Il server ha eseguito i controlli ma non ha registrato il rapporto: nessun ID da aprire.'),
      ...['L1', 'L2', 'L3'].map((lvl) => {
        const v = VERDICT[doc.levels?.[lvl]] ?? VERDICT.inconclusive;
        return h('p', {}, `${lvl} `, pill(v.label, v.tone));
      }));
  }

  async function loadEvents() {
    const invalid = validateFilters(state.filters);
    if (invalid) { setMessage(invalid); return; }
    const ticket = ++listing;
    state.loading = true;
    renderTable();
    const { status, data } = await source.listEvents(state);
    if (!alive() || ticket !== listing) return; // pagina lasciata o richiesta superata
    state.loading = false;
    if (status === 200) {
      state.items = data.items ?? [];
      state.total = data.total ?? 0;
      applyPreselection(state);
    } else {
      if (status === 401) ctx.onSessionExpired?.();
      state.items = []; state.total = 0;
      setMessage(`Elenco dei log non disponibile. ${describeError(status, data).text}`);
    }
    renderTable(); renderCount();
  }

  async function loadGate() {
    const gate = await source.gate().catch(() => 'unknown');
    if (!alive()) return;
    state.gate = gate;
    if (gate === 'failed') state.mode = 'diagnostic';
    renderRun();
  }

  async function run() {
    if (state.busy) return;
    const built = buildAuditBody(state);
    if (!built.ok) { setMessage(built.error); return; }
    state.busy = true; state.unsaved = null;
    setMessage(''); renderRun(); renderUnsaved();
    let result;
    try {
      result = await source.runAudit(built.body);
    } catch (error) {
      result = { status: 0, data: null };
    }
    if (!alive()) return;
    state.busy = false;
    const { status, data } = result;
    if (status === 200 && data?.report_id) {
      ctx.nav(`reports?report_id=${encodeURIComponent(data.report_id)}`);
      return;
    }
    const err = describeError(status, data);
    if (err.action === 'login') ctx.onSessionExpired?.();
    if (err.action === 'diagnostic') { state.mode = 'diagnostic'; state.gate = 'failed'; }
    if (err.action === 'ordinary') { state.mode = 'ordinary'; state.gate = 'open'; }
    if (status === 409 && data?.reason === 'anchoring_in_progress') state.gate = 'anchoring';
    if (err.action === 'unsaved') state.unsaved = data?.report ?? null;
    setMessage(err.text); renderRun(); renderUnsaved();
  }

  // ------------------------------------------------------------------ struttura
  const filterInput = (name, label, attrs = {}) => h('label', {}, label, ' ', h('input', {
    name, value: state.filters[name], autocomplete: 'off', ...attrs,
    oninput: (e) => { state.filters[name] = e.target.value; },
  }));

  refs.table = h('table', {},
    h('thead', {}, h('tr', {}, ['Includi', 'Evento', 'Blocco', 'Azione dichiarata', 'Fonte / invio', 'Ancoraggio']
      .map((t) => h('th', { scope: 'col' }, t)))),
    refs.tbody = h('tbody'));
  refs.prev = h('button', { type: 'button', onclick: () => { state.offset = Math.max(0, state.offset - state.limit); loadEvents(); } }, '← Precedenti');
  refs.next = h('button', { type: 'button', onclick: () => { state.offset += state.limit; loadEvents(); } }, 'Successivi →');
  refs.pageInfo = h('small', { 'aria-live': 'polite' });
  refs.count = h('span', { id: 'num', 'aria-live': 'polite' });
  refs.msg = h('p', { id: 'msg', role: 'alert' });
  refs.run = h('button', { class: 'primary', id: 'run', type: 'button', onclick: run });
  refs.suspended = h('p', { hidden: true }, 'Audit sospeso durante l’ancoraggio.');
  refs.diag = h('p', { class: 'muted', hidden: true },
    'Modalità diagnostica: ammessa dopo un ancoraggio fallito, con il recupero fermo. Le acquisizioni restano sospese.');
  refs.unsaved = h('section', { class: 'card', hidden: true, 'aria-live': 'polite' });
  refs.range = h('div', { class: 'detail', hidden: true },
    'Copertura L3 per ID di blocco ',
    h('label', {}, 'da ', h('input', { id: 'first', type: 'number', min: 1, value: state.first,
      oninput: (e) => { state.first = e.target.value; } })),
    ' ',
    h('label', {}, 'a ', h('input', { id: 'last', type: 'number', min: 1, value: state.last,
      placeholder: 'tutti', oninput: (e) => { state.last = e.target.value; } })),
    h('p', { class: 'muted' }, 'Lascia vuoto "a" per l’intera copertura locale e confermata. L’intervallo include anche gli ID assenti dall’archivio locale.'));

  const filters = h('form', { class: 'row filters', onsubmit: (e) => {
    e.preventDefault(); state.offset = 0; setMessage(''); loadEvents();
  } },
  filterInput('source_id', 'Fonte', { placeholder: 'pam-demo' }),
  filterInput('submission_id', 'Invio', { placeholder: 'v2-001' }),
  filterInput('block_id', 'Blocco', { inputmode: 'numeric', size: 6 }),
  h('button', { type: 'submit' }, 'Filtra'));

  const scopes = h('fieldset', {}, h('legend', {}, 'Verifica'),
    ...[['local', 'Locale · L1 e L2'], ['full', 'Completa · anche L3']].map(([value, label]) =>
      h('label', { class: 'choice' }, h('input', {
        type: 'radio', name: 'scope', value, checked: state.scope === value,
        onchange: () => { state.scope = value; refs.range.hidden = value !== 'full'; },
      }), label)));

  view.replaceChildren(
    h('section', { class: 'card' },
      h('h2', {}, 'Seleziona i log'),
      h('p', { class: 'muted' }, 'L1 controlla i record selezionati. L2 verifica tutti gli eventi dei blocchi che li contengono. L3 confronta l’intervallo con il contratto.'),
      filters,
      h('div', { class: 'scroll' }, refs.table),
      h('div', { class: 'row action' },
        h('span', {},
          h('button', { type: 'button', onclick: () => { state.items.forEach((i) => toggle(state, i, true)); renderTable(); renderCount(); } }, 'Seleziona pagina'),
          ' ',
          h('button', { type: 'button', onclick: () => { state.selected.clear(); renderTable(); renderCount(); } }, 'Deseleziona tutto')),
        h('span', {}, refs.prev, ' ', refs.pageInfo, ' ', refs.next)),
      scopes, refs.range, refs.diag,
      h('div', { class: 'action row' }, refs.count, refs.run),
      refs.suspended, refs.msg),
    refs.unsaved);

  renderTable(); renderCount(); renderRun();
  return Promise.all([loadEvents(), loadGate()]);
}
