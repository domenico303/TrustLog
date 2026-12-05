// Logica pura della schermata Verifica (feature/audit-log-v3). Nessun DOM: testabile con node --test.

export const PAGE_SIZE = 50;
export const MAX_SELECTION = 1000;

export const VERDICT = {
  passed: { label: 'Superato', tone: '' },
  anomalous: { label: 'Anomalia', tone: 'bad' },
  inconclusive: { label: 'Inconclusivo', tone: 'wait' },
  not_requested: { label: 'Non richiesto', tone: 'gray' },
};

export const ANCHOR = {
  confirmed: { label: 'Confermato', tone: '' },
  pending: { label: 'In attesa', tone: 'wait' },
  failed: { label: 'Fallito', tone: 'bad' },
  suspended: { label: 'Sospeso', tone: 'bad' },
};

export const key = (blockId, position) => `${blockId}-${position}`;
export const pad = (n) => String(n).padStart(3, '0');

function positiveInt(raw) {
  if (raw === null || raw === undefined || raw === '') return null;
  const text = String(raw).trim();
  if (!/^[0-9]{1,15}$/.test(text)) return NaN;
  const value = Number(text);
  return value >= 1 ? value : NaN;
}

/** Parametri della rotta (#verify?block_id=N): il blocco preselezionato dalla dashboard. */
export function parseParams(params) {
  const blockId = positiveInt(params?.get?.('block_id'));
  return { blockId: Number.isInteger(blockId) ? blockId : null };
}

export function createState(params) {
  const { blockId } = parseParams(params);
  return {
    filters: { source_id: '', submission_id: '', block_id: blockId ? String(blockId) : '' },
    offset: 0,
    limit: PAGE_SIZE,
    items: [],
    total: 0,
    loading: false,
    selected: new Map(),
    preselect: blockId, // al primo caricamento si selezionano tutti i log del blocco
    scope: 'local',
    mode: 'ordinary',
    gate: 'unknown', // open | anchoring | failed | unknown
    first: blockId ? String(blockId) : '1',
    last: blockId ? String(blockId) : '',
    busy: false,
    message: null,
    unsaved: null,
  };
}

export function eventsPath(state) {
  const q = new URLSearchParams();
  for (const [name, value] of Object.entries(state.filters)) {
    if (String(value).trim() !== '') q.set(name, String(value).trim());
  }
  q.set('offset', String(state.offset));
  q.set('limit', String(state.limit));
  return `/api/v3/admin/events?${q}`;
}

export function validateFilters(filters) {
  const block = positiveInt(filters.block_id);
  if (Number.isNaN(block)) return 'Il blocco deve essere un intero maggiore di zero.';
  for (const name of ['source_id', 'submission_id']) {
    if (String(filters[name]).length > 128) return 'Filtro troppo lungo (massimo 128 caratteri).';
  }
  return null;
}

export function toggle(state, item, on) {
  const k = key(item.block_id, item.position);
  if (on) state.selected.set(k, { block_id: item.block_id, position: item.position });
  else state.selected.delete(k);
}

export function applyPreselection(state) {
  if (state.preselect === null) return;
  for (const item of state.items) {
    if (item.block_id === state.preselect) toggle(state, item, true);
  }
  state.preselect = null;
}

export function summary(selected) {
  const refs = [...selected.values()];
  const blocks = [...new Set(refs.map((r) => r.block_id))].sort((a, b) => a - b);
  return {
    events: refs.length,
    blocks,
    first: blocks.length ? blocks[0] : null,
    last: blocks.length ? blocks[blocks.length - 1] : null,
  };
}

export function summaryText(selected) {
  const s = summary(selected);
  const ev = s.events === 1 ? '1 log selezionato' : `${s.events} log selezionati`;
  const bl = s.blocks.length === 1 ? '1 blocco coinvolto' : `${s.blocks.length} blocchi coinvolti`;
  return `${ev} · ${bl}`;
}

/** Corpo di POST /api/v3/admin/audits, con gli stessi controlli del backend (422). */
export function buildAuditBody(state) {
  const s = summary(state.selected);
  if (s.events === 0) return { ok: false, error: 'Seleziona almeno un log.' };
  if (s.events > MAX_SELECTION) return { ok: false, error: `Seleziona al massimo ${MAX_SELECTION} log.` };
  const selection = [...state.selected.values()]
    .sort((a, b) => a.block_id - b.block_id || a.position - b.position)
    .map(({ block_id, position }) => ({ block_id, position }));
  let first = s.first;
  let last = s.last;
  if (state.scope === 'full') {
    first = positiveInt(state.first) ?? 1;
    last = positiveInt(state.last);
    if (Number.isNaN(first) || Number.isNaN(last)) {
      return { ok: false, error: "Gli estremi dell'intervallo devono essere interi da 1 in su." };
    }
    if (last !== null && last < first) return { ok: false, error: 'La fine precede l’inizio dell’intervallo.' };
    if (s.first < first || (last !== null && s.last > last)) {
      return { ok: false, error: 'L’intervallo deve comprendere tutti i blocchi selezionati.' };
    }
  }
  return { ok: true, body: { first, last, scope: state.scope, mode: state.mode, selection } };
}

/** Testo per l'amministratore e azione suggerita, a partire dalla risposta HTTP. */
export function describeError(status, data) {
  if (status === 0) {
    return { text: 'Nessuna risposta dal server. La verifica non è stata rilanciata: riprova quando la rete è disponibile.' };
  }
  if (status === 401) return { text: 'Sessione scaduta. Accedi di nuovo.', action: 'login' };
  if (status === 403) return { text: 'Accesso negato: sessione o token CSRF non validi.' };
  if (status === 409) {
    const reason = data?.reason;
    if (reason === 'diagnostic_required') {
      return { text: 'Ancoraggio fallito: è ammessa solo la verifica diagnostica. Premi di nuovo per avviarla.', action: 'diagnostic' };
    }
    if (reason === 'diagnostic_not_allowed') {
      return { text: 'Nessun ancoraggio fallito: avvia una verifica ordinaria.', action: 'ordinary' };
    }
    if (reason === 'anchoring_in_progress') return { text: 'Verifica sospesa durante l’ancoraggio. Riprova a conferma ricevuta.' };
    if (reason === 'audit_running') return { text: 'Un altro audit è in corso. Riprova tra poco.' };
    if (reason === 'recovery_running') return { text: 'Recupero in corso: la diagnostica riprende quando il recupero è fermo.' };
    return { text: 'Un ciclo incompatibile è in corso. Riprova tra poco.' };
  }
  if (status === 422) return { text: data?.detail ? `Richiesta non valida: ${data.detail}.` : 'Richiesta non valida.' };
  if (status === 503 && data?.error === 'report_not_saved') {
    return { text: 'Verifica eseguita ma rapporto non salvato: nessun report da aprire. Riprova più tardi.', action: 'unsaved' };
  }
  return { text: `Errore del servizio (${status}). Riprova più tardi.` };
}

export function pageInfo(state) {
  if (!state.total) return 'Nessun log';
  const from = state.offset + 1;
  const to = Math.min(state.offset + state.items.length, state.total);
  return `${from}–${to} di ${state.total}`;
}

/** Modalità e disponibilità a partire dal riepilogo dashboard (se esposto da Database). */
export function gateFromDashboard(data) {
  if (!data || typeof data !== 'object') return 'unknown';
  if (data.acquisition_open === true) return 'open';
  const statuses = (data.incidents || []).map((i) => i.anchor_status);
  if (statuses.includes('pending')) return 'anchoring';
  if (statuses.some((s) => s === 'failed' || s === 'suspended')) return 'failed';
  return 'unknown';
}

export function runLabel(state) {
  return state.mode === 'diagnostic' ? 'Avvia verifica diagnostica' : 'Avvia verifica';
}

/** Scenario della preview del kit → stato del gate. */
export function gateFromScenario(scenario) {
  if (scenario === 'pending') return 'anchoring';
  if (scenario === 'failed') return 'failed';
  return 'open';
}

/** Elenco eventi dalle fixture del kit, con gli stessi filtri e la stessa forma dell'API. */
export function demoEvents(fixture, state) {
  const blocks = [fixture.confirmed, fixture.failed].filter(Boolean);
  const meta = (id) => blocks.find((b) => b.block_id === id) ?? {};
  const f = state.filters;
  const items = (fixture.events ?? [])
    .map((e) => {
      const b = meta(e.block_id);
      return {
        block_id: e.block_id, position: e.position, event_id: e.event_id,
        declared_admin_id: e.admin_id ?? null, action_type: e.action_type ?? null,
        source_id: b.source_id ?? fixture.source_id, submission_id: b.submission_id ?? null,
        anchor_status: b.anchor_status ?? null,
      };
    })
    .filter((e) => (!String(f.block_id).trim() || e.block_id === Number(f.block_id))
      && (!String(f.source_id).trim() || e.source_id === f.source_id.trim())
      && (!String(f.submission_id).trim() || e.submission_id === f.submission_id.trim()))
    .sort((a, b) => a.block_id - b.block_id || a.position - b.position);
  return { items: items.slice(state.offset, state.offset + state.limit), total: items.length };
}
