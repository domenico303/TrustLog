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
const BLOCKS_FETCH_LIMIT = 50;

// Stima indicativa per ancoraggio anchorBlock(uint256, bytes32) su Ethereum:
// ~50.000 gas a prezzo medio di riferimento (Sepolia testnet e gratuita).
const REF_ETH_EUR_RATE = 2760.5;
const EST_SEPOLIA_TX_ETH = 0.00012;

function padBlock(id) {
  return '#' + String(id).padStart(3, '0');
}

function makePill(text, cls = '') {
  const span = document.createElement('span');
  span.className = 'pill' + (cls ? ' ' + cls : '');
  span.textContent = text;
  return span;
}

function makeLink(text, href, external = false, cls = '') {
  const a = document.createElement('a');
  a.textContent = text;
  a.href = href;
  if (cls) a.className = cls;
  if (external) {
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
  }
  return a;
}

function formatDateTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const pad2 = n => String(n).padStart(2, '0');
  return (
    d.getFullYear() +
    '-' +
    pad2(d.getMonth() + 1) +
    '-' +
    pad2(d.getDate()) +
    ' ' +
    pad2(d.getHours()) +
    ':' +
    pad2(d.getMinutes()) +
    ':' +
    pad2(d.getSeconds())
  );
}

function formatEur(amount) {
  return '€ ' + amount.toFixed(2).replace('.', ',');
}

function formatRateEur(rate) {
  const [intPart, decPart] = rate.toFixed(2).split('.');
  const withDots = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, '.');
  return '€ ' + withDots + ',' + decPart;
}

function estimateTxCost(block, ethEur = null) {
  if (block.anchor_status !== 'confirmed') {
    return {
      shortText: block.anchor_status === 'failed' ? 'Non ancorato' : 'In attesa',
      detailText: 'Nessuna transazione confermata',
      chipText: 'Nessun costo registrato',
      isSepolia: false,
    };
  }
  const hasRealHash = typeof block.tx_hash === 'string' && /^0x[0-9a-fA-F]{64}$/.test(block.tx_hash);
  const isSimulated = block.chain_id === 31337 || (!hasRealHash && block.chain_id !== 11155111);
  if (isSimulated) {
    return {
      shortText: '0,00000 ETH (€ 0,00)',
      detailText: '0,00000 ETH (€ 0,00) [Gateway simulato]',
      chipText: 'Simulato · € 0,00',
      isSepolia: false,
    };
  }
  const liveRate = ethEur && typeof ethEur.rate === 'number' && ethEur.rate > 0 ? ethEur.rate : REF_ETH_EUR_RATE;
  const isLive = Boolean(ethEur && ethEur.source && ethEur.source !== 'fallback');
  const rateLabel = isLive
    ? 'Cambio live ' + ethEur.source + ': 1 ETH = ' + formatRateEur(liveRate)
    : 'Cambio rif.: 1 ETH = ' + formatRateEur(liveRate);
  const eur = EST_SEPOLIA_TX_ETH * liveRate;
  return {
    shortText: '~' + EST_SEPOLIA_TX_ETH.toFixed(5) + ' ETH (≈ ' + formatEur(eur) + ')',
    detailText:
      '~' +
      EST_SEPOLIA_TX_ETH.toFixed(5) +
      ' ETH (≈ ' +
      formatEur(eur) +
      ') [' +
      rateLabel +
      ' · Testnet Sepolia gratuita]',
    chipText: isLive ? '€ Cambio live EUR' : '€ Costo stimato in EUR',
    isSepolia: true,
  };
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

function primaryButton(label, action) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'primary';
  button.textContent = label;
  button.onclick = action;
  return button;
}

function openReports(ctx, params) {
  const target = buildReportsHash(params).slice(1);
  if (typeof ctx.nav === 'function') ctx.nav(target);
  else location.hash = target;
}

function navigateToVerify(ctx, blockId) {
  const target = 'verify?block_id=' + encodeURIComponent(String(blockId));
  if (typeof ctx.nav === 'function') ctx.nav(target);
  else location.hash = target;
}

function collectBlockAnomalies(allReports) {
  const map = new Map();
  for (const r of allReports || []) {
    const findings = Array.isArray(r.findings) ? r.findings : [];
    for (const f of findings) {
      if (f && f.verdict === 'anomalous' && f.block_id !== undefined && f.block_id !== null) {
        const bid = Number(f.block_id);
        if (!map.has(bid)) {
          map.set(bid, {
            reportId: r.report_id,
            checkedAt: r.checked_at,
            levels: r.levels || {},
            findings: [],
          });
        }
        const entry = map.get(bid);
        if (entry.reportId === r.report_id) {
          entry.findings.push(f);
        }
      }
    }
    const missing = (r.coverage && Array.isArray(r.coverage.missing_ids)) ? r.coverage.missing_ids : [];
    for (const rawId of missing) {
      const bid = Number(rawId);
      if (!map.has(bid)) {
        map.set(bid, {
          reportId: r.report_id,
          checkedAt: r.checked_at,
          levels: r.levels || {},
          findings: [{ level: 3, verdict: 'anomalous', code: 'missing_local_block', block_id: bid, position: null }],
        });
      }
    }
  }
  return map;
}

function hasAuditAnomaly(lastAudit, anomalyEntry) {
  return Boolean(anomalyEntry);
}

function integritySummary(lastAudit, anomalyEntry) {
  if (anomalyEntry && anomalyEntry.findings.length) {
    const first = anomalyEntry.findings[0];
    const label = 'Anomalia L' + String(first.level ?? '?') + ' · ' + (FINDING_LABELS[first.code] || first.code);
    return { text: label, tone: 'bad' };
  }
  if (!lastAudit || !lastAudit.levels) {
    return { text: 'Mai verificato', tone: 'gray' };
  }
  const vals = Object.values(lastAudit.levels);
  if (vals.includes('inconclusive')) return { text: 'Verifica inconclusiva', tone: 'wait' };
  if (vals.includes('passed')) return { text: 'Verificata con successo', tone: '' };
  return { text: 'Mai verificato', tone: 'gray' };
}

function makeKvLine(label, valueNodeOrText) {
  const p = document.createElement('p');
  p.className = 'detail-kv';
  const strong = document.createElement('strong');
  strong.textContent = label + ': ';
  p.append(strong);
  if (typeof valueNodeOrText === 'string') {
    p.append(valueNodeOrText);
  } else if (valueNodeOrText) {
    p.append(valueNodeOrText);
  }
  return p;
}

function renderBlocksCard(section, blocks, allReports, anomalyMap, activeTab, ctx, ethEur = null) {
  section.textContent = '';

  const titles = {
    confirmed: 'Blocchi ancorati',
    unconfirmed: 'Blocchi non ancorati',
    anomalies: 'Anomalie rilevate',
  };
  const emptyMessages = {
    confirmed: 'Nessun blocco confermato in archivio.',
    unconfirmed: 'Nessun blocco pendente o fallito.',
    anomalies: 'Nessuna anomalia rilevata nelle verifiche eseguite.',
  };

  const heading = document.createElement('h2');
  heading.textContent = titles[activeTab] || 'Blocchi ancorati';
  section.append(heading);

  if (!blocks.length) {
    const empty = document.createElement('p');
    empty.className = 'muted';
    empty.textContent = emptyMessages[activeTab] || 'Nessun blocco disponibile.';
    section.append(empty);
    return;
  }

  const scroll = document.createElement('div');
  scroll.className = 'scroll';
  const table = document.createElement('table');
  const thead = document.createElement('thead');
  const headRow = document.createElement('tr');
  const timeHeader = activeTab === 'unconfirmed' ? 'Stato' : 'Confermato alle';
  for (const label of ['Blocco', 'Fonte', 'Log', timeHeader, 'Costo Transazione', 'Ultima verifica', 'Azione']) {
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
    const anomalyEntry = anomalyMap.get(Number(b.block_id)) || null;
    const cost = estimateTxCost(b, ethEur);

    const idCell = tr.insertCell();
    idCell.textContent = padBlock(b.block_id);

    const sourceCell = tr.insertCell();
    sourceCell.textContent = b.source_id || '—';

    const countCell = tr.insertCell();
    countCell.textContent = b.event_count !== undefined && b.event_count !== null ? String(b.event_count) : '—';

    const timeCell = tr.insertCell();
    if (b.anchor_status === 'confirmed') {
      timeCell.textContent = formatDateTime(b.confirmed_at);
    } else if (b.anchor_status === 'failed') {
      timeCell.append(makePill('Fallito', 'bad'));
    } else if (b.anchor_status === 'pending') {
      timeCell.append(makePill('Pendente', 'wait'));
    } else {
      timeCell.append(makePill('Assente locale', 'bad'));
    }

    const costCell = tr.insertCell();
    costCell.className = 'cost-cell';
    costCell.textContent = cost.shortText;

    const auditCell = tr.insertCell();
    if (anomalyEntry) {
      auditCell.append(
        makeLink(
          'Anomalia · ' + formatDateTime(anomalyEntry.checkedAt),
          buildReportsHash({ reportId: anomalyEntry.reportId })
        )
      );
    } else if (lastAudit && lastAudit.report_id) {
      auditCell.append(
        makeLink(
          formatDateTime(lastAudit.checked_at) || lastAudit.report_id,
          buildReportsHash({ reportId: lastAudit.report_id })
        )
      );
    } else {
      auditCell.textContent = 'Mai verificato';
    }

    const actionCell = tr.insertCell();
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn-ghost';
    btn.textContent = '↗ Verifica';
    btn.onclick = () => navigateToVerify(ctx, b.block_id);
    actionCell.append(btn);

    tbody.append(tr);
  }

  table.append(thead, tbody);
  scroll.append(table);
  section.append(scroll);

  for (let idx = 0; idx < blocks.length; idx++) {
    const b = blocks[idx];
    const lastAudit =
      b.last_audit !== undefined
        ? b.last_audit
        : allReports.find(r => reportMatchesBlock(r, b.block_id)) || null;
    const anomalyEntry = anomalyMap.get(Number(b.block_id)) || null;
    const cost = estimateTxCost(b, ethEur);
    const integ = integritySummary(lastAudit, anomalyEntry);

    const details = document.createElement('details');
    details.className = 'detail';
    if (idx === 0) details.setAttribute('open', '');
    const summary = document.createElement('summary');
    summary.textContent = 'Dettaglio blocco ' + padBlock(b.block_id);
    details.append(summary);

    const box = document.createElement('div');
    box.className = 'report-detail-box';

    // Column 1: Anchor & cryptographic hashes
    const col1 = document.createElement('div');
    const title = document.createElement('div');
    title.className = 'report-detail-title';
    title.textContent = 'REPORT DETTAGLIATO — BLOCCO ' + padBlock(b.block_id);
    col1.append(title);

    const anchorLabel =
      b.anchor_status === 'confirmed'
        ? (cost.isSepolia ? 'Confermato su Ethereum Sepolia' : 'Confermato su gateway simulato')
        : b.anchor_status === 'failed'
          ? 'Fallito (' + String(b.attempts ?? 0) + ' tentativi)'
          : b.anchor_status === 'pending'
            ? 'In attesa di conferma'
            : 'Assente nel database locale (rilevato da L3)';
    col1.append(makeKvLine('Stato ancoraggio', anchorLabel));

    const txUrl = b.explorer_url || explorerTxUrl(b.tx_hash, b.chain_id || 11155111);
    if (b.tx_hash) {
      const txWrap = document.createElement('span');
      const code = document.createElement('code');
      code.textContent = b.tx_hash;
      txWrap.append(code);
      if (txUrl) {
        txWrap.append(' · ', makeLink('Apri su Etherscan Sepolia', txUrl, true));
      }
      col1.append(makeKvLine('Transaction Hash', txWrap));
    }

    if (b.merkle_root) {
      const mrCode = document.createElement('code');
      mrCode.textContent = b.merkle_root;
      col1.append(makeKvLine('Merkle Root', mrCode));
    }

    if (b.block_hash) {
      const bhCode = document.createElement('code');
      bhCode.textContent = b.block_hash;
      col1.append(makeKvLine('Block Hash', bhCode));
    }

    if (b.reason) {
      col1.append(makeKvLine('Motivo', b.reason));
    }

    // Column 2: Timestamp, cost, data, integrity
    const col2 = document.createElement('div');
    col2.append(makeKvLine('Data e ora', formatDateTime(b.confirmed_at || b.closed_at)));
    col2.append(makeKvLine('Costo transazione', cost.detailText));
    col2.append(
      makeKvLine(
        'Dati',
        String(b.event_count ?? '—') +
          ' log · fonte ' +
          (b.source_id || '—') +
          (b.submission_id ? ' · invio ' + b.submission_id : '')
      )
    );

    const integWrap = document.createElement('span');
    integWrap.append(makePill(integ.text, integ.tone));
    const reportRefId = (anomalyEntry && anomalyEntry.reportId) || (lastAudit && lastAudit.report_id);
    col2.append(makeKvLine('Integrità', integWrap));
    const costChip = document.createElement('span');
    costChip.className = 'cost-chip';
    costChip.textContent = cost.chipText;
    col2.append(costChip);

    const col3 = document.createElement('div');
    col3.className = 'detail-cta';
    const verify = primaryButton('Verifica blocco', () => navigateToVerify(ctx, b.block_id));
    const detail = primaryButton('Visualizza report', () =>
      openReports(ctx, { reportId: reportRefId }));
    if (!reportRefId) {
      detail.disabled = true;
      detail.title = 'Nessun report disponibile per questo blocco';
    }
    const history = primaryButton('Visualizza storico report', () =>
      openReports(ctx, { blockId: b.block_id }));
    col3.append(verify, detail, history);

    box.append(col1, col2, col3);
    details.append(box);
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
  section.append(top);

  const list = document.createElement('div');
  list.id = 'list';
  if (!items.length) {
    const empty = document.createElement('p');
    empty.className = 'muted';
    empty.textContent = blockId ? 'Nessuna verifica per questo blocco.' : 'Nessun audit eseguito.';
    list.append(empty);
  } else {
    for (const r of items) {
      const p = document.createElement('p');
      p.style.marginTop = '8px';
      const scopeLabel = r.scope === 'full' ? 'Audit completo' : 'Audit locale';
      const modeLabel = r.mode === 'diagnostic' ? ' (diagnostico)' : '';
      p.append(
        makeLink(
          formatDateTime(r.checked_at) + ' · ' + scopeLabel + modeLabel + ' · ' + r.report_id,
          buildReportsHash({ reportId: r.report_id, blockId, offset })
        )
      );
      if (r.levels) {
        for (const lvl of ['L1', 'L2', 'L3']) {
          if (r.levels[lvl]) {
            p.append(' ', makePill(lvl + ': ' + (LEVEL_LABELS[r.levels[lvl]] || r.levels[lvl]), LEVEL_PILL_CLASS[r.levels[lvl]] || 'gray'));
          }
        }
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
  h2.textContent = 'Report · ' + report.report_id;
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
    formatDateTime(report.checked_at);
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
    fTitle.style.marginTop = '14px';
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

function buildCategories(allBlocks, allReports) {
  const anomalyMap = collectBlockAnomalies(allReports);
  const confirmed = [];
  const unconfirmed = [];
  const anomalies = [];
  const seenBlockIds = new Set();

  for (const b of allBlocks) {
    const bid = Number(b.block_id);
    seenBlockIds.add(bid);
    if (b.anchor_status === 'confirmed') confirmed.push(b);
    else unconfirmed.push(b);

    const lastAudit =
      b.last_audit !== undefined
        ? b.last_audit
        : allReports.find(r => reportMatchesBlock(r, bid)) || null;
    if (hasAuditAnomaly(lastAudit, anomalyMap.get(bid))) {
      anomalies.push(b);
    }
  }

  // Include blocks reported as missing from local DB (QAS-3B)
  for (const [bid, entry] of anomalyMap.entries()) {
    if (!seenBlockIds.has(bid)) {
      anomalies.push({
        block_id: bid,
        source_id: 'archivio locale',
        submission_id: 'Blocco assente',
        event_count: null,
        anchor_status: 'missing',
        confirmed_at: null,
        tx_hash: null,
        last_audit: {
          report_id: entry.reportId,
          checked_at: entry.checkedAt,
          levels: entry.levels,
        },
      });
    }
  }

  anomalies.sort((a, b) => Number(a.block_id) - Number(b.block_id));
  return { confirmed, unconfirmed, anomalies, anomalyMap };
}

function renderTabsAndBlocks(tabsWrap, blocksCard, allBlocks, allReports, ctx, ethEur = null) {
  const cats = buildCategories(allBlocks, allReports);
  let activeTab = 'confirmed';

  function draw() {
    tabsWrap.textContent = '';
    const defs = [
      { id: 'confirmed', label: 'Blocchi ancorati', count: cats.confirmed.length, badgeCls: '' },
      { id: 'unconfirmed', label: 'Blocchi non ancorati', count: cats.unconfirmed.length, badgeCls: cats.unconfirmed.length ? 'warn' : '' },
      { id: 'anomalies', label: 'Anomalie', count: cats.anomalies.length, badgeCls: cats.anomalies.length ? 'bad' : '' },
    ];
    for (const tab of defs) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'report-tab' + (activeTab === tab.id ? ' active' : '');
      btn.append(tab.label + ' ');
      const badge = document.createElement('span');
      badge.className = 'tab-badge' + (tab.badgeCls ? ' ' + tab.badgeCls : '');
      badge.textContent = String(tab.count);
      btn.append(badge);
      btn.onclick = () => {
        activeTab = tab.id;
        draw();
      };
      tabsWrap.append(btn);
    }

    const activeList =
      activeTab === 'unconfirmed'
        ? cats.unconfirmed
        : activeTab === 'anomalies'
          ? cats.anomalies
          : cats.confirmed;
    renderBlocksCard(blocksCard, activeList, allReports, cats.anomalyMap, activeTab, ctx, ethEur);
  }

  draw();
}

export function reports(view, ctx, query = new URLSearchParams()) {
  view.textContent = '';
  const reportId = query.get('report_id');
  const rawBlock = query.get('block_id');
  const blockId = rawBlock && /^\d+$/.test(rawBlock) && Number(rawBlock) >= 1 ? Number(rawBlock) : null;
  const rawOffset = query.get('offset');
  const offset = rawOffset && /^\d+$/.test(rawOffset) ? Number(rawOffset) : 0;
  const limit = DEFAULT_PAGE_SIZE;

  const title = reportId ? 'Dettagli report' : blockId ? 'Storico report' : 'Report';
  const heading = view.closest?.('.main')?.querySelector('.headline h1');
  if (heading) heading.textContent = title;
  const api = isApiMode(ctx);
  const all = !api && typeof ctx.all === 'function' ? ctx.all() : [];
  const base = (ctx.apiBase || '').replace(/\/$/, '') + '/api/v3/admin/';
  const get = path => fetchJson(ctx.fetch || globalThis.fetch.bind(globalThis), base + path, ctx);
  const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });

  // A detail link may carry the history filter and page for the return link.
  if (reportId || blockId) {
    const panel = document.createElement('div');
    panel.setAttribute('aria-live', 'polite');
    const back = primaryButton('Torna indietro', () =>
      openReports(ctx, reportId ? { blockId, offset } : {}));
    back.className += ' action';
    view.append(panel, back);
    if (reportId) {
      panel.id = 'detail';
      const show = doc => renderReportDetail(panel, doc, doc ? null : 'Rapporto non trovato.');
      if (!api) return show(all.find(r => r.report_id === reportId));
      panel.textContent = 'Caricamento report…';
      return get('reports/' + encodeURIComponent(reportId)).then(show).catch(err =>
        renderReportDetail(panel, null, err.message || 'Errore nel caricamento del rapporto.'));
    }

    panel.className = 'card';
    const show = (items, total) => renderReportHistory(panel, items, total, { blockId, offset, limit });
    if (!api) {
      const filtered = all.filter(r => reportMatchesBlock(r, blockId));
      return show(filtered.slice(offset, offset + limit), filtered.length);
    }
    params.set('block_id', String(blockId));
    panel.textContent = 'Caricamento storico…';
    return get('reports?' + params).then(data => {
      const items = Array.isArray(data.items) ? data.items : [];
      show(items, Number(data.total ?? items.length));
    }).catch(err => {
      panel.setAttribute('role', 'alert');
      panel.textContent = err.message || 'Errore nel caricamento dello storico.';
    });
  }

  const tabsWrap = document.createElement('div');
  tabsWrap.className = 'report-tabs';
  const blocksCard = document.createElement('section');
  blocksCard.className = 'card';
  const historyCard = document.createElement('section');
  historyCard.className = 'card';
  view.append(tabsWrap, blocksCard, historyCard);

  if (!api) {
    const blocks = [ctx.fixture?.confirmed, ctx.fixture?.failed].filter(Boolean);
    renderTabsAndBlocks(tabsWrap, blocksCard, blocks, all, ctx);
    renderReportHistory(historyCard, all.slice(offset, offset + limit), all.length, { blockId, offset, limit });
    return;
  }

  blocksCard.textContent = 'Caricamento archivio report…';
  return Promise.all([
    get('blocks?offset=0&limit=' + BLOCKS_FETCH_LIMIT),
    get('reports?' + params),
  ]).then(([blocks, history]) => {
    const items = Array.isArray(history.items) ? history.items : [];
    renderTabsAndBlocks(tabsWrap, blocksCard, Array.isArray(blocks.items) ? blocks.items : [],
      items, ctx, blocks.eth_eur);
    renderReportHistory(historyCard, items, Number(history.total ?? items.length), { blockId, offset, limit });
  }).catch(err => {
    tabsWrap.textContent = '';
    historyCard.textContent = '';
    blocksCard.setAttribute('role', 'alert');
    blocksCard.textContent = err.message || 'Errore durante il caricamento dei report.';
  });
}
