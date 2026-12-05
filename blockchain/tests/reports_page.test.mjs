import test from 'node:test';
import assert from 'node:assert/strict';
import { reports } from '../../backend/app/static/v3/reports/page.mjs';

class FakeElement {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.attributes = {};
    this.className = '';
    this.id = '';
    this.style = {};
    this.href = '';
    this._text = '';
  }
  get textContent() {
    return this._text + this.children.map(c => (typeof c === 'string' ? c : c.textContent)).join('');
  }
  set textContent(val) {
    this._text = String(val ?? '');
    this.children = [];
  }
  append(...nodes) {
    for (const n of nodes) this.children.push(n);
  }
  setAttribute(k, v) {
    this.attributes[k] = String(v);
  }
  insertCell() {
    const td = new FakeElement('td');
    this.children.push(td);
    return td;
  }
  findAll(predicate, acc = []) {
    if (predicate(this)) acc.push(this);
    for (const c of this.children) {
      if (c instanceof FakeElement) c.findAll(predicate, acc);
    }
    return acc;
  }
}

globalThis.document = {
  createElement(tag) {
    return new FakeElement(tag);
  },
};

test('reports API mode: confirmed unaudited block, partial report, unknown report_id, zero RPC', async () => {
  const calls = [];
  const sampleReport = {
    report_id: 'rep-partial-1',
    scope: 'full',
    mode: 'ordinary',
    range: { first: 1, last: 2 },
    source_id: 'pam-demo',
    admin_id: 1,
    checked_at: '2026-12-03T10:00:00Z',
    selection: [{ block_id: 1, position: 0 }],
    levels: { L1: 'passed', L2: 'passed', L3: 'inconclusive' },
    coverage: { expected_ids: [], examined_ids: [1], missing_ids: [], unchecked_ids: [1, 2] },
    chain_view: null,
    findings: [{ level: 3, verdict: 'inconclusive', code: 'rpc_unavailable', block_id: 1, position: null }],
  };

  const fakeFetch = async (url) => {
    calls.push(url);
    if (url.startsWith('/api/v3/admin/blocks')) {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            items: [
              {
                block_id: 1,
                source_id: 'pam-demo',
                submission_id: 'v2-001',
                event_count: 2,
                anchor_status: 'confirmed',
                confirmed_at: '2026-12-01T10:00:00Z',
                tx_hash: '0x918fed492a08dea51408a2b0e6a25782fec20a02c40795aee4252126d5506d8f',
                last_audit: null,
              },
            ],
            total: 1,
          };
        },
      };
    }
    if (url.startsWith('/api/v3/admin/reports?')) {
      return {
        ok: true,
        status: 200,
        async json() {
          return { items: [sampleReport], total: 1 };
        },
      };
    }
    if (url === '/api/v3/admin/reports/rep-partial-1') {
      return { ok: true, status: 200, async json() { return sampleReport; } };
    }
    return { ok: false, status: 404, async json() { return { error: 'report_not_found' }; } };
  };

  const view = new FakeElement('div');
  await reports(
    view,
    { mode: 'api', fetch: fakeFetch, nav() {} },
    new URLSearchParams('report_id=rep-partial-1')
  );

  const text = view.textContent;
  assert.match(text, /Mai verificato/);
  assert.match(text, /rep-partial-1/);
  assert.match(text, /Inconclusivo/);
  assert.match(text, /Nodo Sepolia irraggiungibile/);
  assert.match(text, /Apri su Etherscan Sepolia/);
  assert.equal(calls.length, 3);
  assert.ok(calls.every(u => u.startsWith('/api/v3/admin/')));

  // Unknown report_id shows explicit not-found error
  const viewMissing = new FakeElement('div');
  await reports(
    viewMissing,
    { mode: 'api', fetch: fakeFetch, nav() {} },
    new URLSearchParams('report_id=unknown-999')
  );
  assert.match(viewMissing.textContent, /Rapporto non trovato/);
});

test('reports API mode: empty archive and 401 redirect callback without fixture fallback', async () => {
  let unauthorizedCalled = false;
  const emptyView = new FakeElement('div');
  await reports(
    emptyView,
    {
      mode: 'api',
      async fetch() {
        return { ok: true, status: 200, async json() { return { items: [], total: 0 }; } };
      },
    },
    new URLSearchParams()
  );
  assert.match(emptyView.textContent, /Nessun blocco confermato in archivio/);
  assert.match(emptyView.textContent, /Nessun audit eseguito/);

  const unauthView = new FakeElement('div');
  await reports(
    unauthView,
    {
      mode: 'api',
      onUnauthorized() { unauthorizedCalled = true; },
      async fetch() {
        return { ok: false, status: 401, async json() { return { error: 'unauthorized' }; } };
      },
    },
    new URLSearchParams()
  );
  assert.equal(unauthorizedCalled, true);
  assert.match(unauthView.textContent, /Sessione scaduta/);
});
