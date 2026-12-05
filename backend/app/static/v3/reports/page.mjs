const LEVEL_LABELS = {
  passed: 'Superato',
  anomalous: 'Anomalia',
  inconclusive: 'Inconclusivo',
  not_requested: 'Non richiesto',
};

const LEVEL_PILL_CLASS = {
  passed: '',
  anomalous: 'bad',
  inconclusive: 'wait',
  not_requested: 'gray',
};

const FINDING_LABELS = {
  missing_local_block: 'Blocco assente nel database locale',
  rpc_unavailable: 'Nodo Sepolia irraggiungibile',
  unconfirmed: 'Ancoraggio non ancora confermato on-chain',
  hash_mismatch: 'Hash del blocco diverso dal riferimento on-chain',
  digest_mismatch: 'Digest del record alterato (L1)',
  invalid_signature: 'Firma Ed25519 mancante o non valida (L2)',
  merkle_mismatch: 'Merkle root incoerente con i record (L2)',
  prev_hash_mismatch: 'Collegamento al blocco precedente alterato (L2)',
};

const SEPOLIA_EXPLORER = 'https://sepolia.etherscan.io';
const DEFAULT_PAGE_SIZE = 10;

function padBlock(id) {
  return '#' + String(id).padStart(3, '0');
}

function makePill(text, cls = '') {
  const span = document.createElement('span');
  span.className = 'pill' + (cls ? ' ' + cls : '');
  span.textContent = text;
  return span;
}

function makeLink(text, href, external = false) {
  const a = document.createElement('a');
  a.textContent = text;
  a.href = href;
  if (external) {
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
  }
  return a;
}

function explorerTxUrl(txHash, chainId = 11155111) {
  if (!txHash || chainId !== 11155111) return null;
  const normalized = txHash.startsWith('0x') ? txHash : '0x' + txHash;
  return SEPOLIA_EXPLORER + '/tx/' + normalized;
}

function explorerAddressUrl(address, chainId = 11155111) {
  if (!address || chainId !== 11155111 || !address.startsWith('0x') || address.length !== 42) {
    return null;
  }
  return SEPOLIA_EXPLORER + '/address/' + address;
}

function reportMatchesBlock(report, blockId) {
  const cov = report.coverage || {};
  for (const key of ['expected_ids', 'examined_ids', 'missing_ids', 'unchecked_ids']) {
    if (Array.isArray(cov[key]) && cov[key].includes(blockId)) return true;
  }
  if (Array.isArray(report.selection) && report.selection.some(s => s && s.block_id === blockId)) {
    return true;
  }
  if (Array.isArray(report.findings) && report.findings.some(f => f && f.block_id === blockId)) {
    return true;
  }
  const rng = report.range || {};
  if (typeof rng.first === 'number' && typeof rng.last === 'number') {
    return blockId >= rng.first && blockId <= rng.last;
  }
  return false;
}

function buildReportsHash({ reportId = null, blockId = null, offset = 0 } = {}) {
  const params = new URLSearchParams();
  if (reportId) params.set('report_id', reportId);
  if (blockId) params.set('block_id', String(blockId));
  if (offset > 0) params.set('offset', String(offset));
  const qs = params.toString();
  return '#reports' + (qs ? '?' + qs : '');
}

async function fetchJson(fetcher, url, ctx) {
  const res = await fetcher(url, {
    method: 'GET',
    credentials: 'same-origin',
    headers: { Accept: 'application/json' },
  });
  if (res.status === 401) {
    if (typeof ctx.onUnauthorized === 'function') ctx.onUnauthorized();
    const err = new Error('Sessione scaduta. Effettua nuovamente l’accesso.');
    err.status = 401;
    throw err;
  }
  if (res.status === 403) {
    const err = new Error('Accesso negato.');
    err.status = 403;
    throw err;
  }
  if (res.status === 404) {
    const err = new Error('Rapporto non trovato.');
    err.status = 404;
    throw err;
  }
  if (!res.ok) {
    const err = new Error('Errore nella lettura dal backend (HTTP ' + res.status + ').');
    err.status = res.status;
    throw err;
  }
  return res.json();
}

function isApiMode(ctx) {
  return Boolean(ctx && (ctx.mode === 'api' || ctx.api || ctx.useApi === true || typeof ctx.fetch === 'function'));
}

function renderConfirmedBlocks(section, blocks, allReports, ctx) {
  section.textContent = '';
  const heading = document.createElement('h2');
  heading.textContent = 'Blocchi ancorati';
  section.append(heading);

  if (!blocks.length) {
    const empty = document.createElement('p');
    empty.className = 'muted';
    empty.textContent = 'Nessun blocco confermato in archivio.';
    section.append(empty);
    return;
  }

  const scroll = document.createElement('div');
  scroll.className = 'scroll';
  const table = document.createElement('table');
  const thead = document.createElement('thead');
  const headRow = document.createElement('tr');
  for (const label of ['Blocco', 'Fonte', 'Log', 'Confermato alle', 'Ultima verifica', 'Azione']) {
    const th = document.createElement('th');
    th.textContent = label;
    headRow.append(th);
  }
  thead.append(headRow);
  const tbody = document.createElement('tbody');

  for (const b of blocks) {
    const tr = document.createElement('tr');
    const lastAudit =
      b.last_audit !== undefined
        ? b.last_audit
        : allReports.find(r => reportMatchesBlock(r, b.block_id)) || null;

    const idCell = tr.insertCell();
    idCell.textContent = padBlock(b.block_id);
    const sourceCell = tr.insertCell();
    sourceCell.textContent = b.source_id || '—';
    const countCell = tr.insertCell();
    countCell.textContent = String(b.event_count ?? '—');
    const timeCell = tr.insertCell();
    timeCell.textContent = b.confirmed_at || '—';

    const auditCell = tr.insertCell();
    if (lastAudit && lastAudit.report_id) {
      auditCell.append(
        makeLink(
          lastAudit.checked_at || lastAudit.report_id,
          buildReportsHash({ reportId: lastAudit.report_id })
        )
      );
    } else {
      auditCell.textContent = 'Mai verificato';
    }

    const actionCell = tr.insertCell();
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = 'Verifica questi log';
    btn.onclick = () => {
      const target = 'verify?block_id=' + encodeURIComponent(String(b.block_id));
      if (typeof ctx.nav === 'function') ctx.nav(target);
      else location.hash = target;
    };
    actionCell.append(btn);
    tbody.append(tr);
  }

  table.append(thead, tbody);
  scroll.append(table);
  section.append(scroll);

  for (const b of blocks) {
    const details = document.createElement('details');
    details.className = 'detail';
    const summary = document.createElement('summary');
    summary.textContent = 'Dettaglio blocco ' + padBlock(b.block_id);
    details.append(summary);

    const meta = document.createElement('p');
    meta.textContent =
      'Fonte ' +
      (b.source_id || '—') +
      ' · invio ' +
      (b.submission_id || '—') +
      ' · ' +
      String(b.event_count ?? 0) +
      ' log · stato confermato';
    details.append(meta);

    const txUrl = b.explorer_url || explorerTxUrl(b.tx_hash, b.chain_id || 11155111);
    if (b.tx_hash) {
      const txLine = document.createElement('p');
      txLine.append('Transazione: ');
      const code = document.createElement('code');
      code.textContent = b.tx_hash;
      txLine.append(code);
      if (txUrl) {
        txLine.append(' · ', makeLink('Apri su Etherscan Sepolia', txUrl, true));
      }
      details.append(txLine);
    }

    const filterLink = document.createElement('p');
    filterLink.append(
      makeLink(
        'Filtra storico report per blocco ' + padBlock(b.block_id),
        buildReportsHash({ blockId: b.block_id })
      )
    );
    details.append(filterLink);
    section.append(details);
  }
}

function renderReportHistory(section, items, total, { blockId, offset, limit }) {
  section.textContent = '';
  const top = document.createElement('div');
  top.className = 'row';
  const heading = document.createElement('h2');
  heading.textContent = blockId
    ? 'Storico verifiche · blocco ' + padBlock(blockId)
    : 'Storico verifiche';
  top.append(heading);
  if (blockId) {
    top.append(makeLink('Mostra tutti i blocchi', buildReportsHash()));
  }
  section.append(top);

  const list = document.createElement('div');
  list.id = 'list';
  if (!items.length) {
    const empty = document.createElement('p');
    empty.className = 'muted';
    empty.textContent = 'Nessun audit eseguito.';
    list.append(empty);
  } else {
    for (const r of items) {
      const p = document.createElement('p');
      const scopeLabel = r.scope === 'full' ? 'Audit completo' : 'Audit locale';
      const modeLabel = r.mode === 'diagnostic' ? ' (diagnostico)' : '';
      p.append(
        makeLink(
          (r.checked_at || '—') + ' · ' + scopeLabel + modeLabel + ' · ' + r.report_id,
          buildReportsHash({ reportId: r.report_id, blockId, offset })
        )
      );
      if (r.levels && r.levels.L3) {
        p.append(' ', makePill('L3: ' + (LEVEL_LABELS[r.levels.L3] || r.levels.L3), LEVEL_PILL_CLASS[r.levels.L3] || 'gray'));
      }
      list.append(p);
    }
  }
  section.append(list);

  if (total > limit || offset > 0) {
    const pager = document.createElement('div');
    pager.className = 'row action';
    const info = document.createElement('small');
    const start = total === 0 ? 0 : offset + 1;
    const end = Math.min(offset + items.length, total);
    info.textContent = 'Mostrati ' + start + '–' + end + ' di ' + total;
    pager.append(info);

    const navWrap = document.createElement('div');
    if (offset > 0) {
      navWrap.append(
        makeLink('← Precedente', buildReportsHash({ blockId, offset: Math.max(0, offset - limit) }))
      );
    }
    if (offset + items.length < total) {
      if (offset > 0) navWrap.append(' · ');
      navWrap.append(
        makeLink('Successiva →', buildReportsHash({ blockId, offset: offset + limit }))
      );
    }
    pager.append(navWrap);
    section.append(pager);
  }
}

function renderReportDetail(container, report, errorMessage = null) {
  container.textContent = '';
  if (errorMessage) {
    const card = document.createElement('section');
    card.className = 'card';
    const alert = document.createElement('p');
    alert.setAttribute('role', 'alert');
    alert.textContent = errorMessage;
    card.append(alert);
    container.append(card);
    return;
  }
  if (!report) return;

  const card = document.createElement('section');
  card.className = 'card result';
  card.setAttribute('aria-live', 'polite');

  const head = document.createElement('div');
  head.className = 'row';
  const h2 = document.createElement('h2');
  h2.textContent = 'Dettaglio report · ' + report.report_id;
  head.append(
    h2,
    makePill(
      report.scope === 'full' ? 'Completo · L1–L3' : 'Locale · L1–L2',
      'gray'
    )
  );
  card.append(head);

  const meta = document.createElement('p');
  const rng = report.range || {};
  const selectionCount = Array.isArray(report.selection) ? report.selection.length : 0;
  meta.textContent =
    'Fonte ' +
    (report.source_id || '—') +
    ' · ' +
    selectionCount +
    ' log selezionati · intervallo ' +
    String(rng.first ?? '—') +
    '–' +
    String(rng.last ?? '—') +
    ' · modalità ' +
    (report.mode === 'diagnostic' ? 'diagnostica' : 'ordinaria') +
    ' · eseguito ' +
    (report.checked_at || '—');
  card.append(meta);

  const levels = report.levels || {};
  for (const [lvl, verdict] of Object.entries(levels)) {
    const line = document.createElement('p');
    line.append(lvl + ' · ', makePill(LEVEL_LABELS[verdict] || verdict, LEVEL_PILL_CLASS[verdict] || 'gray'));
    card.append(line);
  }

  const cov = report.coverage || {};
  const covLine = document.createElement('p');
  covLine.className = 'muted';
  const fmtIds = arr => (Array.isArray(arr) && arr.length ? arr.map(padBlock).join(', ') : 'nessuno');
  covLine.textContent =
    'Copertura — attesi on-chain: ' +
    fmtIds(cov.expected_ids) +
    ' · esaminati: ' +
    fmtIds(cov.examined_ids) +
    ' · mancanti: ' +
    fmtIds(cov.missing_ids) +
    ' · non verificabili: ' +
    fmtIds(cov.unchecked_ids);
  card.append(covLine);

  const cv = report.chain_view;
  if (cv && typeof cv === 'object') {
    const chainP = document.createElement('p');
    chainP.append(
      'Riferimento Ethereum (chain_id ' +
        String(cv.chain_id) +
        ', altezza ' +
        String(cv.height) +
        ', last_id ' +
        String(cv.last_id) +
        '): contratto '
    );
    const contractCode = document.createElement('code');
    contractCode.textContent = cv.contract || '—';
    chainP.append(contractCode);
    const addrUrl = cv.explorer_url || explorerAddressUrl(cv.contract, cv.chain_id);
    if (addrUrl) {
      chainP.append(' · ', makeLink('Apri contratto su Etherscan', addrUrl, true));
    }
    if (cv.block_ref) {
      const refSmall = document.createElement('small');
      refSmall.style.display = 'block';
      refSmall.textContent = 'block_ref: ' + cv.block_ref;
      chainP.append(refSmall);
    }
    card.append(chainP);
  } else if (report.scope === 'full') {
    const noRef = document.createElement('p');
    noRef.className = 'muted';
    noRef.textContent = 'Riferimento Ethereum non acquisito (verifica L3 parziale/inconclusiva).';
    card.append(noRef);
  }

  const findings = Array.isArray(report.findings) ? report.findings : [];
  if (findings.length) {
    const fTitle = document.createElement('h3');
    fTitle.textContent = 'Anomalie e motivi rilevati';
    card.append(fTitle);
    for (const f of findings) {
      const p = document.createElement('p');
      const posText = f.position !== null && f.position !== undefined ? ' · posizione ' + f.position : '';
      p.textContent =
        'L' +
        String(f.level ?? '?') +
        ' · Blocco ' +
        padBlock(f.block_id) +
        posText +
        ' · ' +
        (FINDING_LABELS[f.code] || f.code);
      card.append(p);
    }
  }

  container.append(card);
}

export function reports(view, ctx, query = new URLSearchParams()) {
  view.textContent = '';
  const blocksCard = document.createElement('section');
  blocksCard.className = 'card';
  const historyCard = document.createElement('section');
  historyCard.className = 'card';
  const detailWrap = document.createElement('div');
  detailWrap.id = 'detail';
  view.append(blocksCard, historyCard, detailWrap);

  const reportId = query.get('report_id');
  const rawBlock = query.get('block_id');
  const blockId = rawBlock && /^\d+$/.test(rawBlock) && Number(rawBlock) >= 1 ? Number(rawBlock) : null;
  const rawOffset = query.get('offset');
  const offset = rawOffset && /^\d+$/.test(rawOffset) ? Number(rawOffset) : 0;
  const limit = DEFAULT_PAGE_SIZE;

  if (!isApiMode(ctx)) {
    const all = typeof ctx.all === 'function' ? ctx.all() : [];
    const confirmed = ctx.fixture && ctx.fixture.confirmed ? [ctx.fixture.confirmed] : [];
    const filtered = blockId ? all.filter(r => reportMatchesBlock(r, blockId)) : all;
    const pageItems = filtered.slice(offset, offset + limit);

    renderConfirmedBlocks(blocksCard, confirmed, all, ctx);
    renderReportHistory(historyCard, pageItems, filtered.length, { blockId, offset, limit });
    if (reportId) {
      const found = all.find(x => x.report_id === reportId) || null;
      renderReportDetail(detailWrap, found, found ? null : 'Rapporto non trovato.');
    }
    return;
  }

  const fetcher = ctx.fetch || globalThis.fetch.bind(globalThis);
  const apiBase = (ctx.apiBase || '').replace(/\/$/, '');

  const loading = document.createElement('p');
  loading.className = 'muted';
  loading.textContent = 'Caricamento archivio report…';
  blocksCard.append(loading);

  const blocksParams = new URLSearchParams({
    anchor_status: 'confirmed',
    offset: '0',
    limit: String(limit),
  });
  const reportsParams = new URLSearchParams({
    offset: String(offset),
    limit: String(limit),
  });
  if (blockId) reportsParams.set('block_id', String(blockId));

  return (async () => {
    try {
      const [blocksRes, reportsRes] = await Promise.all([
        fetchJson(fetcher, apiBase + '/api/v3/admin/blocks?' + blocksParams.toString(), ctx),
        fetchJson(fetcher, apiBase + '/api/v3/admin/reports?' + reportsParams.toString(), ctx),
      ]);
      const blockItems = Array.isArray(blocksRes.items) ? blocksRes.items : [];
      const reportItems = Array.isArray(reportsRes.items) ? reportsRes.items : [];
      const reportTotal = Number(reportsRes.total ?? reportItems.length);

      renderConfirmedBlocks(blocksCard, blockItems, reportItems, ctx);
      renderReportHistory(historyCard, reportItems, reportTotal, { blockId, offset, limit });
    } catch (err) {
      blocksCard.textContent = '';
      historyCard.textContent = '';
      const alert = document.createElement('p');
      alert.setAttribute('role', 'alert');
      alert.textContent = err.message || 'Errore durante il caricamento dei report.';
      blocksCard.append(alert);
      return;
    }

    if (reportId) {
      try {
        const doc = await fetchJson(
          fetcher,
          apiBase + '/api/v3/admin/reports/' + encodeURIComponent(reportId),
          ctx
        );
        renderReportDetail(detailWrap, doc, null);
      } catch (err) {
        renderReportDetail(
          detailWrap,
          null,
          err.status === 404 ? 'Rapporto non trovato.' : err.message || 'Errore nel caricamento del rapporto.'
        );
      }
    }
  })();
}
