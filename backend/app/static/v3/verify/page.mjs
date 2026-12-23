// Schermata Verifica della console V3 (feature/audit-log-v3).
//
// Contratto del kit (shared/shell.mjs):
//   export function verify(view, ctx, query)
//   ctx.nav(path)                 navigazione, es. 'reports?report_id=ID'
//   ctx.fixture, ctx.scenario     dati e scenario della preview locale
//   ctx.save(report)              storico dimostrativo della scheda
// Con ctx.api si usano solo le API autenticate (/api/v3/admin/events e /audits).
// Nessun innerHTML con dati: tutto il testo passa da textContent.

import { makeReport } from '../shared/model.mjs';
import {
  ANCHOR, VERDICT, applyPreselection, buildAuditBody, createState, demoEvents, describeError,
  eventsPath, gateFromDashboard, gateFromScenario, key, pad, pageInfo, runLabel, summary,
  summaryText, toggle, validateFilters,
} from './model.mjs';

const ALL_COMPANIES = '__ALL__';

const ACTION_LABELS = {
  login: 'Accesso (login)',
  logout: 'Disconnessione (logout)',
  read: 'Consultazione registro',
  view: 'Consultazione registro',
  query: 'Interrogazione archivio',
  export: 'Esportazione dati',
  create: 'Creazione risorsa',
  update: 'Modifica configurazione',
  delete: 'Eliminazione record',
  role_change: 'Modifica privilegi',
};

function formatAction(actionType) {
  if (!actionType) return '—';
  const keyName = String(actionType).toLowerCase();
  return ACTION_LABELS[keyName] || String(actionType);
}

function companyNameOf(item) {
  const meta = item && typeof item.metadata === 'object' ? item.metadata : null;
  const fromMeta = meta && typeof meta.azienda === 'string' ? meta.azienda.trim() : '';
  if (fromMeta) return fromMeta;
  const fromOrg = meta && typeof meta.company === 'string' ? meta.company.trim() : '';
  if (fromOrg) return fromOrg;
  return item.source_id || 'Altre fonti';
}

function plural(n, singular, pluralWord) {
  return `${n} ${n === 1 ? singular : pluralWord}`;
}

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
  const params = new URLSearchParams(query);
  if (!live && !params.get('block_id')) params.set('block_id', String(ctx.fixture.events[0]?.block_id ?? 1));
  const state = createState(params);

  // UI view state: active company filter & explicit L3 mode ('selected' | 'all' | 'custom')
  let activeCompany = null;
  let l3Mode = state.preselect ? 'selected' : 'selected';
  const refs = {};
  const alive = () => view.isConnected;
  let listing = 0;

  const setMessage = (text) => { refs.msg.textContent = text ?? ''; };

  function syncL3RangeFromSelection() {
    if (l3Mode === 'selected') {
      const s = summary(state.selected);
      if (s.first !== null && s.last !== null) {
        state.first = String(s.first);
        state.last = String(s.last);
      } else {
        state.first = '1';
        state.last = '';
      }
    } else if (l3Mode === 'all') {
      state.first = '1';
      state.last = '';
    }
    if (refs.firstInput) refs.firstInput.value = state.first;
    if (refs.lastInput) refs.lastInput.value = state.last;
    renderL3ModeUI();
  }

  function renderCount() {
    const base = summaryText(state.selected);
    refs.count.textContent = `${base} nei controlli locali`;
    if (l3Mode === 'selected') syncL3RangeFromSelection();
  }

  function renderScopeCards() {
    refs.cardLocal.className = `scope-card${state.scope === 'local' ? ' selected' : ''}`;
    refs.cardFull.className = `scope-card${state.scope === 'full' ? ' selected' : ''}`;
    refs.radioLocal.checked = state.scope === 'local';
    refs.radioFull.checked = state.scope === 'full';
    refs.range.hidden = state.scope !== 'full';
  }

  function renderL3ModeUI() {
    if (!refs.btnL3Selected || !refs.btnL3All) return;
    refs.btnL3Selected.className = `l3-mode-btn${l3Mode === 'selected' ? ' active' : ''}`;
    refs.btnL3All.className = `l3-mode-btn${l3Mode === 'all' ? ' active' : ''}`;
    if (l3Mode === 'selected') {
      const s = summary(state.selected);
      if (s.blocks.length === 1) {
        refs.l3Note.textContent = `Confronto mirato: verifica solo il blocco #${pad(s.first)} contro l’hash ancorato su blockchain.`;
      } else if (s.blocks.length > 1) {
        refs.l3Note.textContent = `Confronto mirato: verifica i blocchi selezionati (dal #${pad(s.first)} al #${pad(s.last)}) contro la blockchain.`;
      } else {
        refs.l3Note.textContent = 'Seleziona uno o più log sopra: l’intervallo L3 si adatterà automaticamente ai soli blocchi scelti.';
      }
    } else if (l3Mode === 'all') {
      refs.l3Note.textContent = 'Verifica l’intera catena dal blocco 1 all’ultimo ancorato: include anche i blocchi di altre aziende e rileva eventuali blocchi cancellati nel database locale (QAS-3B).';
    } else {
      refs.l3Note.textContent = 'Intervallo personalizzato: deve comprendere tutti i blocchi selezionati sopra. Lascia vuoto "Al blocco" per arrivare fino all’ultimo ancorato.';
    }
  }

  function renderRun() {
    const blocked = state.gate === 'anchoring';
    refs.run.textContent = state.busy ? 'Verifica in corso…' : runLabel(state);
    refs.run.disabled = state.busy || blocked;
    refs.suspended.hidden = !blocked;
    refs.diag.hidden = state.mode !== 'diagnostic';
  }

  function groupItemsByCompany() {
    const companies = new Map();
    for (const item of state.items) {
      const name = companyNameOf(item);
      if (!companies.has(name)) {
        companies.set(name, { name, blockIds: new Set(), items: [] });
      }
      const entry = companies.get(name);
      entry.blockIds.add(item.block_id);
      entry.items.push(item);
    }
    return [...companies.values()];
  }

  function renderWorkspace() {
    const companies = groupItemsByCompany();

    // Pick default active company if none or no longer present
    if (!companies.length) {
      activeCompany = null;
    } else if (activeCompany !== ALL_COMPANIES && !companies.some((c) => c.name === activeCompany)) {
      activeCompany = companies[0].name;
    }

    // Left panel: Aziende
    const companyButtons = [];
    if (companies.length > 1) {
      const totalBlocks = new Set(state.items.map((i) => i.block_id)).size;
      companyButtons.push(
        h('button', {
          type: 'button',
          class: `company-item${activeCompany === ALL_COMPANIES ? ' active' : ''}`,
          onclick: () => { activeCompany = ALL_COMPANIES; renderWorkspace(); },
        }, h('span', {}, 'Tutte le aziende'), h('small', {}, plural(totalBlocks, 'blocco', 'blocchi'))),
      );
    }
    for (const c of companies) {
      companyButtons.push(
        h('button', {
          type: 'button',
          class: `company-item${activeCompany === c.name ? ' active' : ''}`,
          onclick: () => { activeCompany = c.name; renderWorkspace(); },
        }, h('span', {}, c.name), h('small', {}, plural(c.blockIds.size, 'blocco', 'blocchi'))),
      );
    }
    if (!companyButtons.length) {
      companyButtons.push(h('p', { class: 'muted' }, state.loading ? 'Caricamento…' : 'Nessuna azienda trovata.'));
    }
    refs.companyList.replaceChildren(...companyButtons);

    // Right panel: Blocchi di <Azienda>
    const visibleItems = activeCompany === ALL_COMPANIES
      ? state.items
      : state.items.filter((i) => companyNameOf(i) === activeCompany);

    refs.blocksTitle.textContent = !activeCompany
      ? 'Blocchi'
      : activeCompany === ALL_COMPANIES
        ? 'Tutti i blocchi'
        : `Blocchi di ${activeCompany}`;

    if (!visibleItems.length) {
      refs.blocksArea.replaceChildren(
        h('p', { class: 'muted', style: 'margin-top:12px' },
          state.loading ? 'Caricamento log…' : 'Nessun log corrisponde ai filtri.'),
      );
    } else {
      const blocksMap = new Map();
      for (const item of visibleItems) {
        if (!blocksMap.has(item.block_id)) blocksMap.set(item.block_id, []);
        blocksMap.get(item.block_id).push(item);
      }
      const blockNodes = [];
      for (const [blockId, events] of blocksMap.entries()) {
        const firstEv = events[0];
        const anchor = ANCHOR[firstEv.anchor_status] ?? { label: firstEv.anchor_status ?? '—', tone: 'gray' };
        const allChecked = events.every((ev) => state.selected.has(key(ev.block_id, ev.position)));
        const blockHeading = firstEv.submission_id
          ? `Blocco #${pad(blockId)} · ${firstEv.submission_id}`
          : `Blocco #${pad(blockId)}`;

        const selectBlockBtn = h('button', {
          type: 'button',
          class: 'btn-ghost',
          onclick: () => {
            const nextState = !allChecked;
            for (const ev of events) toggle(state, ev, nextState);
            state.unsaved = null;
            renderWorkspace();
            renderCount();
            renderUnsaved();
          },
        }, allChecked ? 'Deseleziona blocco' : 'Seleziona blocco');

        const rows = events.map((item) => {
          const k = key(item.block_id, item.position);
          return h('tr', {},
            h('td', { style: 'width:40px' }, h('input', {
              type: 'checkbox',
              class: 'log',
              value: k,
              checked: state.selected.has(k),
              'aria-label': `Seleziona evento ${item.event_id} del blocco ${pad(item.block_id)}, posizione ${item.position}`,
              onchange: (e) => {
                toggle(state, item, e.target.checked);
                state.unsaved = null;
                renderWorkspace();
                renderCount();
                renderUnsaved();
              },
            })),
            h('td', {}, h('strong', {}, item.event_id)),
            h('td', {}, formatAction(item.action_type)),
            h('td', {}, item.declared_admin_id ?? '—'));
        });

        blockNodes.push(
          h('div', { class: 'block-group' },
            h('div', { class: 'block-group-head' },
              h('div', {},
                h('h3', {}, blockHeading),
                h('small', {}, `Sistema sorgente: ${firstEv.source_id ?? '—'} · ${events.length} log`)),
              h('div', { class: 'block-group-right' },
                pill(anchor.label, anchor.tone),
                selectBlockBtn)),
            h('div', { class: 'scroll' },
              h('table', {},
                h('thead', {}, h('tr', {},
                  h('th', { scope: 'col', 'aria-label': 'Seleziona' }, ''),
                  h('th', { scope: 'col' }, 'Evento'),
                  h('th', { scope: 'col' }, 'Operazione registrata'),
                  h('th', { scope: 'col' }, 'Account dichiarato'))),
                h('tbody', {}, ...rows)))),
        );
      }
      refs.blocksArea.replaceChildren(...blockNodes);
    }

    refs.pageInfo.textContent = pageInfo(state);
    refs.prev.disabled = state.loading || state.offset === 0;
    refs.next.disabled = state.loading || state.offset + state.items.length >= state.total;
    refs.blocksArea.setAttribute('aria-busy', String(state.loading));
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
    renderWorkspace();
    const { status, data } = await source.listEvents(state);
    if (!alive() || ticket !== listing) return;
    state.loading = false;
    if (status === 200) {
      state.items = data.items ?? [];
      state.total = data.total ?? 0;
      const targetBlock = state.preselect;
      applyPreselection(state);
      if (targetBlock !== null) {
        const match = state.items.find((i) => i.block_id === targetBlock);
        if (match) activeCompany = companyNameOf(match);
      }
    } else {
      if (status === 401) ctx.onSessionExpired?.();
      state.items = [];
      state.total = 0;
      setMessage(`Elenco dei log non disponibile. ${describeError(status, data).text}`);
    }
    renderWorkspace();
    renderCount();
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
    state.busy = true;
    state.unsaved = null;
    setMessage('');
    renderRun();
    renderUnsaved();
    let result;
    try {
      result = await source.runAudit(built.body);
    } catch {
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
    setMessage(err.text);
    renderRun();
    renderUnsaved();
  }

  // ------------------------------------------------------------------ UI structure
  const filterInputs = {};
  const filterField = (name, label, placeholder, extra = {}) => {
    const input = h('input', {
      name,
      value: state.filters[name],
      placeholder,
      autocomplete: 'off',
      oninput: (e) => { state.filters[name] = e.target.value; },
      ...extra,
    });
    filterInputs[name] = input;
    return h('div', { class: 'filter-field' }, h('label', {}, label), input);
  };

  const resetBtn = h('button', {
    type: 'button',
    onclick: () => {
      state.filters.source_id = '';
      state.filters.submission_id = '';
      state.filters.block_id = '';
      filterInputs.source_id.value = '';
      filterInputs.submission_id.value = '';
      filterInputs.block_id.value = '';
      state.offset = 0;
      activeCompany = null;
      setMessage('');
      loadEvents();
    },
  }, 'Tutti');

  const filtersForm = h('form', {
    class: 'filter-bar',
    onsubmit: (e) => {
      e.preventDefault();
      state.offset = 0;
      activeCompany = null;
      setMessage('');
      loadEvents();
    },
  },
  filterField('source_id', 'Fonte', 'Es. pam-demo'),
  filterField('submission_id', 'Invio', 'Es. Test L1'),
  filterField('block_id', 'Blocco', 'Es. 2', { inputmode: 'numeric' }),
  h('div', { class: 'filter-actions' },
    h('button', { type: 'submit' }, 'Filtra'),
    resetBtn));

  refs.companyList = h('div', { class: 'company-list' });
  refs.blocksTitle = h('h2', {}, 'Blocchi');
  refs.blocksArea = h('div', {});
  refs.prev = h('button', { type: 'button', onclick: () => { state.offset = Math.max(0, state.offset - state.limit); loadEvents(); } }, '← Precedenti');
  refs.next = h('button', { type: 'button', onclick: () => { state.offset += state.limit; loadEvents(); } }, 'Successivi →');
  refs.pageInfo = h('small', { 'aria-live': 'polite' });

  const workspaceGrid = h('div', { class: 'verify-grid' },
    h('section', { class: 'card' },
      h('h2', {}, 'Aziende'),
      refs.companyList),
    h('section', { class: 'card' },
      refs.blocksTitle,
      refs.blocksArea,
      h('div', { class: 'row action' },
        h('span', {},
          h('button', {
            type: 'button',
            onclick: () => {
              const target = activeCompany === ALL_COMPANIES || !activeCompany
                ? state.items
                : state.items.filter((i) => companyNameOf(i) === activeCompany);
              target.forEach((i) => toggle(state, i, true));
              renderWorkspace();
              renderCount();
            },
          }, 'Seleziona visibili'),
          ' ',
          h('button', {
            type: 'button',
            onclick: () => {
              state.selected.clear();
              renderWorkspace();
              renderCount();
            },
          }, 'Deseleziona tutto')),
        h('span', {}, refs.prev, ' ', refs.pageInfo, ' ', refs.next))));

  // Scope cards ("Come vuoi verificare i dati?")
  refs.radioLocal = h('input', {
    type: 'radio',
    name: 'scope',
    value: 'local',
    checked: state.scope === 'local',
    onchange: () => {
      state.scope = 'local';
      renderScopeCards();
    },
  });
  refs.radioFull = h('input', {
    type: 'radio',
    name: 'scope',
    value: 'full',
    checked: state.scope === 'full',
    onchange: () => {
      state.scope = 'full';
      syncL3RangeFromSelection();
      renderScopeCards();
    },
  });

  refs.cardLocal = h('label', { class: 'scope-card selected' },
    refs.radioLocal,
    h('div', {},
      h('strong', {}, 'Controlla i dati locali'),
      h('small', {}, 'L1 verifica i log selezionati.'),
      h('small', {}, 'L2 controlla tutti gli eventi dei blocchi coinvolti.')));

  refs.cardFull = h('label', { class: 'scope-card' },
    refs.radioFull,
    h('div', {},
      h('strong', {}, 'Confronta anche con la blockchain'),
      h('small', {}, 'Esegue gli stessi controlli locali e aggiunge L3.'),
      h('small', {}, 'L3 confronta i blocchi con il riferimento di ancoraggio.')));

  // L3 mode toggle (single/selected blocks vs full chain) + numeric range inputs
  refs.btnL3Selected = h('button', {
    type: 'button',
    class: 'l3-mode-btn active',
    onclick: () => {
      l3Mode = 'selected';
      syncL3RangeFromSelection();
    },
  }, 'Solo i blocchi selezionati');

  refs.btnL3All = h('button', {
    type: 'button',
    class: 'l3-mode-btn',
    onclick: () => {
      l3Mode = 'all';
      syncL3RangeFromSelection();
    },
  }, 'Tutta la catena (dal blocco 1 all’ultimo)');

  refs.firstInput = h('input', {
    id: 'first',
    type: 'number',
    min: 1,
    value: state.first,
    oninput: (e) => {
      state.first = e.target.value;
      l3Mode = 'custom';
      renderL3ModeUI();
    },
  });

  refs.lastInput = h('input', {
    id: 'last',
    type: 'number',
    min: 1,
    value: state.last,
    placeholder: 'Ultimo disponibile',
    oninput: (e) => {
      state.last = e.target.value;
      l3Mode = 'custom';
      renderL3ModeUI();
    },
  });

  refs.l3Note = h('p', { class: 'l3-note' });

  refs.range = h('div', { class: 'l3-panel', hidden: true },
    h('div', { class: 'l3-top' },
      h('div', {},
        h('strong', {}, 'Ambito del confronto L3'),
        h('div', { class: 'l3-mode-group' }, refs.btnL3Selected, refs.btnL3All)),
      h('div', { class: 'l3-inputs' },
        h('label', {}, 'Dal blocco', refs.firstInput),
        h('label', {}, 'Al blocco', refs.lastInput))),
    refs.l3Note);

  refs.count = h('span', { id: 'num', class: 'muted', 'aria-live': 'polite' });
  refs.msg = h('p', { id: 'msg', role: 'alert' });
  refs.run = h('button', { class: 'primary', id: 'run', type: 'button', onclick: run });
  refs.suspended = h('p', { hidden: true, class: 'muted' }, 'Audit sospeso durante l’ancoraggio.');
  refs.diag = h('p', { class: 'muted', hidden: true, style: 'margin-top:10px' },
    'Modalità diagnostica: ammessa dopo un ancoraggio fallito, con il recupero fermo. Le acquisizioni restano sospese.');
  refs.unsaved = h('section', { class: 'card', hidden: true, 'aria-live': 'polite' });

  const verifyCard = h('section', { class: 'card' },
    h('h2', {}, 'Come vuoi verificare i dati?'),
    h('fieldset', {},
      h('div', { class: 'scope-grid' }, refs.cardLocal, refs.cardFull)),
    refs.range,
    refs.diag,
    h('div', { class: 'verify-footer' }, refs.count, refs.run),
    refs.suspended,
    refs.msg);

  view.replaceChildren(
    h('section', { class: 'card' }, filtersForm),
    workspaceGrid,
    verifyCard,
    refs.unsaved);

  renderScopeCards();
  renderL3ModeUI();
  renderWorkspace();
  renderCount();
  renderRun();
  return Promise.all([loadEvents(), loadGate()]);
}
