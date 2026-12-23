import { fetchDashboard } from "./api.mjs";

function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
}

function localTime(value) {
    if (!value) return "non disponibile";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "non disponibile" : date.toLocaleString("it-IT");
}

function timeOnly(value) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function plural(n, singular, pluralWord) {
    return `${n} ${n === 1 ? singular : pluralWord}`;
}

async function fetchRecentReports(signal) {
    try {
        const response = await fetch("/api/v3/admin/reports?offset=0&limit=50", {
            credentials: "same-origin",
            headers: { Accept: "application/json" },
            signal,
        });
        if (!response.ok) return null;
        const data = await response.json();
        return Array.isArray(data?.items) ? data.items : [];
    } catch {
        return null;
    }
}

function analyzeReports(reports) {
    const hasReports = Array.isArray(reports) && reports.length > 0;
    const latestByBlock = new Map();
    const anomalousByBlock = new Map();

    if (!hasReports) {
        return { hasReports: false, latestByBlock, anomalousByBlock };
    }

    // reports are sorted newest-first by backend
    for (const report of reports) {
        const covered = new Set();
        const cov = report.coverage || {};
        for (const key of ["expected_ids", "examined_ids", "missing_ids", "unchecked_ids"]) {
            for (const id of cov[key] || []) covered.add(Number(id));
        }
        for (const s of report.selection || []) {
            if (s && s.block_id !== undefined) covered.add(Number(s.block_id));
        }
        for (const f of report.findings || []) {
            if (f && f.block_id !== undefined) covered.add(Number(f.block_id));
        }

        const blockAnomLevels = new Map();
        for (const f of report.findings || []) {
            if (f && f.verdict === "anomalous" && f.block_id !== undefined) {
                const bid = Number(f.block_id);
                if (!blockAnomLevels.has(bid)) blockAnomLevels.set(bid, new Set());
                blockAnomLevels.get(bid).add(`L${f.level ?? "?"}`);
            }
        }
        for (const id of cov.missing_ids || []) {
            const bid = Number(id);
            if (!blockAnomLevels.has(bid)) blockAnomLevels.set(bid, new Set());
            blockAnomLevels.get(bid).add("L3");
        }

        for (const bid of covered) {
            if (!latestByBlock.has(bid)) {
                const anomLevels = blockAnomLevels.get(bid);
                latestByBlock.set(bid, {
                    reportId: report.report_id,
                    checkedAt: report.checked_at,
                    levels: report.levels || {},
                    anomalousLevels: anomLevels ? [...anomLevels].sort() : [],
                });
                if (anomLevels && anomLevels.size > 0) {
                    anomalousByBlock.set(bid, {
                        reportId: report.report_id,
                        checkedAt: report.checked_at,
                        levels: [...anomLevels].sort(),
                    });
                }
            }
        }
    }

    return { hasReports, latestByBlock, anomalousByBlock };
}

function updateHeaderPill(acquisitionOpen) {
    const slot = document.getElementById("head-status");
    if (!slot) return;
    const pill = element(
        "span",
        acquisitionOpen ? "Invio log abilitato" : "Invio log sospeso",
        acquisitionOpen ? "pill head-pill" : "pill head-pill warn",
    );
    slot.replaceChildren(pill);
}

function makeKpiCard(label, valueText, toneClass, subText) {
    const card = element("div", undefined, "kpi-card");
    card.append(
        element("div", label, "kpi-label"),
        element("b", valueText, `kpi-value ${toneClass}`.trim()),
        element("div", subText, "kpi-sub"),
    );
    return card;
}

function makeRecoverButton(incident, recover) {
    const wrap = element("span");
    const retry = element("button", "Riprova ancoraggio", "btn");
    const message = element("span", "");
    message.setAttribute("role", "status");
    message.className = "muted";
    message.style.marginLeft = "8px";
    retry.type = "button";
    retry.onclick = async () => {
        retry.disabled = true;
        try {
            const result = await recover(incident.block_id);
            if (result.status === 202) {
                message.textContent = "Recupero in coda.";
                return;
            }
            message.textContent = result.status === 409
                ? "Stato cambiato o verifica in corso. Attendi il prossimo aggiornamento."
                : "Recupero non disponibile.";
        } catch {
            message.textContent = "Richiesta interrotta. Verifica lo stato del blocco.";
        } finally {
            retry.disabled = false;
        }
    };
    wrap.append(retry, message);
    return wrap;
}

function showSummary(area, summary, reportStats, recover) {
    const fragment = document.createDocumentFragment();

    updateHeaderPill(summary.acquisition_open);

    const confirmed = Array.isArray(summary.recent_blocks) ? summary.recent_blocks : [];
    const incidents = Array.isArray(summary.incidents) ? summary.incidents : [];
    const pendingCount = incidents.filter((i) => i.anchor_status === "pending").length;
    const failedCount = incidents.filter((i) => i.anchor_status === "failed").length;
    const anomalyCount = reportStats.anomalousByBlock.size;

    // 3 KPI cards
    const kpiGrid = element("div", undefined, "kpi-grid");
    kpiGrid.append(
        makeKpiCard(
            "Blocchi ancorati",
            String(confirmed.length),
            "ok",
            "Confermati dal gateway",
        ),
        makeKpiCard(
            "Blocchi non ancorati",
            String(incidents.length),
            "warn",
            `${plural(pendingCount, "pendente", "pendenti")} · ${plural(failedCount, "fallito", "falliti")}`,
        ),
        makeKpiCard(
            "Blocchi con anomalie",
            reportStats.hasReports ? String(anomalyCount) : "—",
            "bad",
            reportStats.hasReports ? "Dalle verifiche di integrità" : "Nessuna verifica eseguita",
        ),
    );
    fragment.append(kpiGrid);

    // Failed incident banners (keeps section.alert + "Riprova ancoraggio" contract for recovery flow)
    for (const incident of incidents) {
        if (incident.anchor_status !== "failed") continue;
        const box = element("section", undefined, "alert incident-banner");
        const left = element("div");
        const title = element("h3", `Blocco ${incident.block_id} · ${incident.submission_id || incident.source_id}`);
        const detail = element(
            "p",
            `${incident.source_id} · ${incident.event_count} log · Tentativi: ${incident.attempts} · ${incident.reason || "Motivo non disponibile"}`,
        );
        left.append(element("span", "Ancoraggio fallito", "pill bad"), " ", title, detail);

        const actions = element("div", undefined, "incident-actions");
        if (recover) {
            actions.append(makeRecoverButton(incident, recover));
        }
        const recovery = element("a", "Apri gestione del blocco", "btn-ghost");
        recovery.href = "/admin/blocks/" + encodeURIComponent(incident.block_id);
        actions.append(recovery);

        box.append(left, actions);
        fragment.append(box);
    }

    // "Blocchi da controllare" table when anomalies or incidents exist
    const triageRows = [];
    const seenIds = new Set();

    for (const [bid, anom] of reportStats.anomalousByBlock.entries()) {
        const matchConfirmed = confirmed.find((b) => Number(b.block_id) === bid);
        const matchIncident = incidents.find((b) => Number(b.block_id) === bid);
        const src = matchConfirmed || matchIncident;
        seenIds.add(bid);
        triageRows.push({
            block_id: bid,
            submission_id: src?.submission_id || `Blocco ${bid}`,
            source_id: src?.source_id || "archivio",
            anchor_status: src?.anchor_status || "missing",
            integrityLabel: `Anomalia ${anom.levels.join("/")}`,
            integrityTone: "bad",
            actionLabel: "Apri report",
            actionHref: `#reports?report_id=${encodeURIComponent(anom.reportId)}`,
        });
    }

    for (const inc of incidents) {
        const bid = Number(inc.block_id);
        if (seenIds.has(bid)) continue;
        seenIds.add(bid);
        const isFailed = inc.anchor_status === "failed";
        const latest = reportStats.latestByBlock.get(bid);
        triageRows.push({
            block_id: bid,
            submission_id: inc.submission_id || `Blocco ${bid}`,
            source_id: inc.source_id,
            anchor_status: inc.anchor_status,
            integrityLabel: latest ? "Verificato" : "Da verificare",
            integrityTone: latest ? "ok" : "muted",
            actionLabel: isFailed ? "Apri recupero" : "Vedi dettaglio",
            actionHref: isFailed
                ? "/admin/blocks/" + encodeURIComponent(bid)
                : "#verify?block_id=" + encodeURIComponent(bid),
        });
    }

    if (triageRows.length > 0) {
        const triageCard = element("section", undefined, "card");
        const head = element("div", undefined, "card-head");
        head.append(
            element("h2", "Blocchi da controllare"),
            element("small", plural(triageRows.length, "blocco", "blocchi")),
        );
        triageCard.append(head);

        const scroll = element("div", undefined, "scroll");
        const table = element("table");
        const thead = element("thead");
        const headTr = element("tr");
        for (const col of ["Caricamento", "Ancoraggio", "Verifica di integrità", "Azione"]) {
            headTr.append(element("th", col));
        }
        thead.append(headTr);

        const tbody = element("tbody");
        for (const row of triageRows) {
            const tr = element("tr");

            const tdLoad = element("td");
            const strong = element("strong", row.submission_id);
            const sub = element("div", `Blocco ${row.block_id} · ${row.source_id}`, "muted");
            sub.style.fontSize = "0.82rem";
            tdLoad.append(strong, sub);

            const tdAnchor = element("td");
            if (row.anchor_status === "confirmed") {
                tdAnchor.append(element("span", "Confermato", "pill"));
            } else if (row.anchor_status === "failed") {
                tdAnchor.append(element("span", "Fallito", "pill bad"));
            } else if (row.anchor_status === "pending") {
                tdAnchor.append(element("span", "Pendente", "pill wait"));
            } else {
                tdAnchor.append(element("span", "Assente locale", "pill bad"));
            }

            const tdIntegrity = element("td");
            const statusClass = row.integrityTone === "bad"
                ? "triage-status-bad"
                : row.integrityTone === "ok"
                    ? "triage-status-ok"
                    : "triage-status-muted";
            tdIntegrity.append(element("span", row.integrityLabel, statusClass));

            const tdAction = element("td");
            const link = element("a", row.actionLabel, "link-action");
            link.href = row.actionHref;
            tdAction.append(link);

            tr.append(tdLoad, tdAnchor, tdIntegrity, tdAction);
            tbody.append(tr);
        }

        table.append(thead, tbody);
        scroll.append(table);
        triageCard.append(scroll);
        fragment.append(triageCard);
    }

    // "Ultimi ancoraggi confermati" card (keeps <article> + "Verifica questi log" link contract)
    const recent = element("section", undefined, "card");
    recent.append(element("h2", "Ultimi ancoraggi confermati"));
    if (!confirmed.length) {
        recent.append(element("p", "Nessun ancoraggio confermato.", "muted"));
    } else {
        const list = element("div", undefined, "confirmed-list");
        for (const block of confirmed) {
            const item = element("article", undefined, "confirmed-row");
            const left = element("div");
            const label = block.submission_id
                ? `Blocco ${block.block_id} · ${block.submission_id}`
                : `Blocco ${block.block_id} · ${block.source_id}`;
            left.append(
                element("h3", label),
                element(
                    "p",
                    `${block.source_id} · ${block.event_count} log · Confermato alle ${timeOnly(block.confirmed_at)}`,
                ),
            );
            const verify = element("a", "Verifica questi log", "btn");
            verify.href = "#verify?block_id=" + encodeURIComponent(block.block_id);
            item.append(left, verify);
            list.append(item);
        }
        recent.append(list);
    }
    fragment.append(recent);

    fragment.append(element("p", `Stato aggiornato il ${localTime(summary.updated_at)}`, "dash-footer"));
    area.replaceChildren(fragment);
}

export function liveDashboard(view, onExpired, recover) {
    const status = element("p", "Caricamento dashboard...", "muted");
    status.setAttribute("role", "status");
    const area = element("div");
    view.replaceChildren(status, area);

    const controller = new AbortController();
    let loading = false;
    let stopped = false;
    let hasData = false;

    function stop() {
        if (stopped) return;
        stopped = true;
        controller.abort();
        clearInterval(timer);
        observer.disconnect();
        window.removeEventListener("pageshow", refresh);
        document.removeEventListener("visibilitychange", refresh);
        const slot = document.getElementById("head-status");
        if (slot) slot.replaceChildren();
    }

    async function refresh() {
        if (!view.isConnected) { stop(); return; }
        if (stopped || loading || document.hidden) return;
        loading = true;
        try {
            const [summary, reports] = await Promise.all([
                fetchDashboard({ signal: controller.signal }),
                fetchRecentReports(controller.signal),
            ]);
            if (stopped || !view.isConnected) return;
            const reportStats = analyzeReports(reports);
            showSummary(area, summary, reportStats, recover);
            hasData = true;
            status.textContent = "";
        } catch (error) {
            if (stopped || !view.isConnected) return;
            if (error.status === 401) {
                area.replaceChildren();
                status.textContent = "Sessione scaduta. ";
                const login = element("a", "Accedi di nuovo");
                login.href = "/console/#login";
                status.append(login);
                stop();
                onExpired?.();
            } else if (error.status === 403) {
                area.replaceChildren();
                status.textContent = "Accesso alla dashboard negato.";
                stop();
            } else {
                status.textContent = hasData
                    ? "Aggiornamento fallito. Sono visibili gli ultimi dati ricevuti."
                    : "Dashboard non disponibile. Nuovo tentativo tra 10 secondi.";
            }
        } finally {
            loading = false;
        }
    }

    const timer = setInterval(refresh, 10000);
    const observer = new MutationObserver(() => {
        if (!view.isConnected) stop();
    });
    observer.observe(document.body, { childList: true, subtree: true });
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("pageshow", refresh);
    void refresh();
    return stop;
}
