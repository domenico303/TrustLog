// node --test backend/app/static/v3/verify/model.test.mjs
import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  applyPreselection, buildAuditBody, createState, describeError, eventsPath,
  gateFromDashboard, pageInfo, runLabel, summaryText, toggle, validateFilters,
} from './model.mjs';

const ev = (block_id, position) => ({ block_id, position, event_id: `e${position + 1}` });

test('il blocco della dashboard filtra l’elenco e preseleziona i suoi log', () => {
  const s = createState(new URLSearchParams('block_id=3'));
  assert.equal(s.filters.block_id, '3');
  assert.match(eventsPath(s), /block_id=3/);
  s.items = [ev(3, 0), ev(3, 1)];
  applyPreselection(s);
  assert.equal(summaryText(s.selected), '2 log selezionati · 1 blocco coinvolto');
  assert.equal(s.preselect, null);
});

test('parametro di rotta non valido ignorato', () => {
  assert.equal(createState(new URLSearchParams('block_id=0')).preselect, null);
  assert.equal(createState(new URLSearchParams('block_id=abc')).filters.block_id, '');
});

test('selezione vuota non produce richieste', () => {
  const r = buildAuditBody(createState(new URLSearchParams()));
  assert.equal(r.ok, false);
  assert.equal(r.error, 'Seleziona almeno un log.');
});

test('scope local: intervallo dai blocchi scelti, selezione ordinata', () => {
  const s = createState(new URLSearchParams());
  toggle(s, ev(2, 1), true); toggle(s, ev(1, 0), true); toggle(s, ev(2, 0), true);
  const r = buildAuditBody(s);
  assert.deepEqual(r.body, {
    first: 1, last: 2, scope: 'local', mode: 'ordinary',
    selection: [{ block_id: 1, position: 0 }, { block_id: 2, position: 0 }, { block_id: 2, position: 1 }],
  });
  toggle(s, ev(2, 0), false);
  assert.equal(buildAuditBody(s).body.selection.length, 2);
});

test('scope full: fine vuota = intera copertura; intervallo deve comprendere la selezione', () => {
  const s = createState(new URLSearchParams());
  toggle(s, ev(2, 0), true);
  s.scope = 'full'; s.first = '1'; s.last = '';
  assert.deepEqual(buildAuditBody(s).body, {
    first: 1, last: null, scope: 'full', mode: 'ordinary', selection: [{ block_id: 2, position: 0 }],
  });
  s.last = '1';
  assert.match(buildAuditBody(s).error, /comprendere/);
  s.first = '3'; s.last = '2';
  assert.match(buildAuditBody(s).error, /precede/);
  s.first = 'x';
  assert.match(buildAuditBody(s).error, /interi/);
});

test('409 di coordinamento: diagnostica proposta, altri motivi spiegati', () => {
  assert.equal(describeError(409, { reason: 'diagnostic_required' }).action, 'diagnostic');
  assert.match(describeError(409, { reason: 'audit_running' }).text, /altro audit/);
  assert.match(describeError(409, { reason: 'anchoring_in_progress' }).text, /sospesa/);
  assert.equal(describeError(401).action, 'login');
  assert.equal(describeError(503, { error: 'report_not_saved' }).action, 'unsaved');
  assert.match(describeError(0).text, /non è stata rilanciata/);
  assert.match(describeError(422, { detail: 'seleziona almeno un log' }).text, /seleziona almeno/);
});

test('gate dalla dashboard e testo del pulsante', () => {
  assert.equal(gateFromDashboard({ acquisition_open: true }), 'open');
  assert.equal(gateFromDashboard({ acquisition_open: false, incidents: [{ anchor_status: 'pending' }] }), 'anchoring');
  assert.equal(gateFromDashboard({ acquisition_open: false, incidents: [{ anchor_status: 'failed' }] }), 'failed');
  assert.equal(gateFromDashboard(null), 'unknown');
  assert.equal(runLabel({ mode: 'diagnostic' }), 'Avvia verifica diagnostica');
});

test('filtri e paginazione', () => {
  assert.match(validateFilters({ block_id: '-2', source_id: '', submission_id: '' }), /intero/);
  assert.equal(validateFilters({ block_id: '', source_id: 'pam-demo', submission_id: '' }), null);
  assert.equal(pageInfo({ total: 0, offset: 0, items: [] }), 'Nessun log');
  assert.equal(pageInfo({ total: 120, offset: 50, items: new Array(50) }), '51–100 di 120');
});

test('preview del kit: eventi dalle fixture e gate dallo scenario', async () => {
  const { readFile } = await import('node:fs/promises');
  const { demoEvents, gateFromScenario } = await import('./model.mjs');
  const fixture = JSON.parse(await readFile(new URL('../shared/fixtures.json', import.meta.url)));
  const s = createState(new URLSearchParams('block_id=1'));
  const page = demoEvents(fixture, s);
  assert.equal(page.total, 2);
  assert.deepEqual(page.items.map((i) => [i.block_id, i.position, i.anchor_status]), [[1, 0, 'confirmed'], [1, 1, 'confirmed']]);
  s.filters.block_id = '2';
  assert.equal(demoEvents(fixture, s).total, 0);
  assert.equal(gateFromScenario('pending'), 'anchoring');
  assert.equal(gateFromScenario('failed'), 'failed');
  assert.equal(gateFromScenario('normal'), 'open');
});

test('contratto del kit: verify/page.mjs esporta verify', async () => {
  const src = await (await import('node:fs/promises')).readFile(new URL('./page.mjs', import.meta.url), 'utf8');
  assert.match(src, /export function verify\(view, ctx, query/);
});
