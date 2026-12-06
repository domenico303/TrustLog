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

function showSummary(area, summary, recover) {
    const fragment = document.createDocumentFragment();

    const gate = element("section", undefined, "card");
    gate.append(
        element("h2", "Stato acquisizioni"),
        element("p", summary.acquisition_open ? "Aperte" : "Sospese",
                summary.acquisition_open ? "pill" : "pill wait"),
        element("p", `Stato letto il ${localTime(summary.updated_at)}`, "muted"),
    );
    fragment.append(gate);

    for (const incident of summary.incidents) {
        const failed = incident.anchor_status === "failed";
        const box = element("section", undefined, failed ? "alert" : "card");
        box.append(
            element("span", failed ? "Critico" : "In attesa", failed ? "pill bad" : "pill wait"),
            element("h2", `Blocco ${incident.block_id} · ${incident.source_id}`),
            element("p", `${incident.event_count} log · Tentativi: ${incident.attempts}`),
        );
        if (incident.reason || failed) {
            box.append(element("p", incident.reason || "Motivo non disponibile"));
        }
        if (!failed && incident.next_retry_at) {
            box.append(element("p", `Prossimo tentativo previsto: ${localTime(incident.next_retry_at)}`));
        }
        const verify = element("a", "Verifica questi log", "btn");
        verify.href = "#verify?block_id=" + encodeURIComponent(incident.block_id);
        box.append(verify);
        if (failed && recover) {
            const retry = element("button", "Riprova ancoraggio", "btn");
            const message = element("p", "");
            message.setAttribute("role", "status");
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
            box.append(retry, message);
        }
        if (failed) {
            const recovery = element("a", "Apri gestione del blocco", "btn");
            recovery.href = "/admin/blocks/" + encodeURIComponent(incident.block_id);
            box.append(recovery);
        }
        fragment.append(box);
    }

    const recent = element("section", undefined, "card");
    recent.append(element("h2", "Ultimi ancoraggi confermati"));
    if (!summary.recent_blocks.length) {
        recent.append(element("p", "Nessun ancoraggio confermato."));
    }
    for (const block of summary.recent_blocks) {
        const item = element("article", undefined, "detail");
        const verify = element("a", "Verifica questi log", "btn");
        verify.href = "#verify?block_id=" + encodeURIComponent(block.block_id);
        item.append(
            element("h3", `Blocco ${block.block_id} · ${block.source_id}`),
            element("p", `${block.event_count} log · Confermato il ${localTime(block.confirmed_at)}`),
            verify,
        );
        recent.append(item);
    }
    fragment.append(recent);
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
    }

    async function refresh() {
        if (!view.isConnected) { stop(); return; }
        if (stopped || loading || document.hidden) return;
        loading = true;
        try {
            const summary = await fetchDashboard({ signal: controller.signal });
            if (stopped || !view.isConnected) return;
            showSummary(area, summary, recover);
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
