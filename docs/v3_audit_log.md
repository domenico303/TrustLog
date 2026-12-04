# V3 · feature/audit-log-v3 — Verifica

Branch `feature/audit-log-v3`, creato dal kit `fd4a736` su `integration/v3`. Consegna
della guida V3, pagina 7: selezione dei log e dell'intervallo, orchestrazione L1/L2/L3,
rapporto persistente e schermata `verify/page.mjs`.

Il branch usa le porte del kit (`app/application/ports/v3.py`) senza modificarle e non
tocca `index.html`, `shared/`, le altre pagine, `app/main.py` né il bootstrap.
L'integrazione proposta a Domenico è in `v3_audit_log_integration.patch`.

## File consegnati

| File | Contenuto |
| --- | --- |
| `backend/app/application/use_cases/v3_audit.py` | `RunAudit` (audit per intervallo) e `ListEvents` (consultazione). Autorizzazione nel caso d'uso. |
| `backend/app/adapters/api/v3_verify.py` | `GET /api/v3/admin/events`, `POST /api/v3/admin/audits`. |
| `backend/app/static/v3/verify/page.mjs` | Schermata Verifica con il contratto del kit `verify(view, ctx, query)`. |
| `backend/app/static/v3/verify/model.mjs` | Logica pura della schermata, testabile con Node. |
| `backend/app/infrastructure/v3_audit_wiring.py` | Composizione: `postgres_v3_audit(v2, pool)`, `simulated_v3_audit(...)`, `LazyChainReader`, `install(app, ...)`. |
| `backend/app/infrastructure/v3_simulated.py` | Fake conformi alle porte del kit, con iniezione di guasti (solo test e preview). |
| `backend/app/infrastructure/v3_audit_preview.py`, `verify/preview.html` | Preview di sviluppo con backend reale e adattatori simulati. |
| `backend/tests/test_v3_admin_audit.py`, `v3_support.py` | 64 test: caso d'uso, HTTP, formato del kit, QAS, preview. |
| `backend/app/static/v3/verify/model.test.mjs` | 10 test JavaScript (`node --test`). |
| `docs/v3_audit_log_integration.patch` | Modifica proposta a `main.py` e `bootstrap.py`. |
| `docs/v3_audit_report_example.json` | Rapporto reale (ultimo blocco cancellato in locale). |
| `docs/v3_audit_log_screens/` | Prova visuale: preview col backend e shell del kit. |

## Contratto HTTP

Sessione e CSRF sono quelli V2: cookie `trustlog_session`, header `X-CSRF-Token`
(valore di `GET /api/v2/admin/session`). La sessione si risolve prima di leggere il body
e il caso d'uso ricontrolla l'identità. Tutte le risposte hanno `Cache-Control: no-store`.

### `GET /api/v3/admin/events`

Filtri `source_id`, `submission_id`, `block_id`, `offset` (≥ 0), `limit` (1–100,
default 50). Risposta `{"items", "total", "offset", "limit"}`, in ordine di blocco e
posizione, con posizione da zero. Ogni elemento ha `block_id`, `position`, `event_id`,
`timestamp`, `declared_admin_id`, `action_type`, `metadata`, `source_id`,
`submission_id` e `anchor_status`. Nessun payload e nessuna decifratura.

### `POST /api/v3/admin/audits`

```json
{"first": 1, "last": 1, "scope": "local", "mode": "ordinary",
 "selection": [{"block_id": 1, "position": 0}]}
```

`first` vale 1 se omesso; `last: null` significa intera copertura locale e confermata.

| Esito | Corpo |
| --- | --- |
| 200 | `{"report_id", "report"}`: rapporto già salvato, anche se parziale |
| 401 | `{"error": "unauthorized"}`: senza sessione, scaduta o revocata |
| 403 | `{"error": "csrf"}` oppure `{"error": "forbidden"}` (account disattivato) |
| 409 | `{"error": "cycle_busy", "reason"}`: motivo preso da `CycleBusy` (`audit_running`, `anchoring_in_progress`, `diagnostic_required`, …) |
| 422 | `{"error": "invalid_request", "code", "detail"}`: `empty_selection`, `selection_outside_range`, `invalid_range`, `unknown_event`, `unknown_block`, … |
| 503 | `{"error": "report_not_saved", "report"}`: controlli eseguiti, salvataggio fallito, nessun ID da aprire |

### Rapporto (formato del kit)

Campi del kit, gli stessi di `shared/fixtures.json` (voce `inconclusive`) letti da
`reports/page.mjs`: `report_id`, `scope`, `mode`, `range`, `source_id`, `admin_id`
(account TrustLog), `checked_at`, `selection`, `levels` (`{"L1": "passed", "L2": …,
"L3": …}`), `coverage` (`expected_ids`, `examined_ids`, `missing_ids`,
`unchecked_ids`), `chain_view`, `findings` (`level` numerico 1–3, `verdict`, `code`,
`block_id`, `position`).

Aggiunte dell'audit-log: `checked_by`, `requested`, `source_ids`, `selected_blocks`,
`block_ids` (per il filtro report, inclusi gli ID mancanti), `level_reasons`,
`chain_error`, `coverage.checked_ids`, `coverage.complete`, `missing_checks`,
`interrupted`, `limits`, `outcome`.

Esiti: `passed`, `anomalous`, `inconclusive`. Con `scope: local`, L3 vale
`not_requested`. Codici L3 allineati alle etichette della pagina Report:
`missing_local_block`, `rpc_unavailable`, `unconfirmed`, `hash_mismatch`.

## Regole applicate

- **L1** su `check_records`, filtrato sulle posizioni selezionate.
- **L2** su `check_structure` per ogni blocco che contiene un log selezionato. Il
  predecessore si carica anche fuori intervallo; per il blocco 1 si usano 32 byte zero.
  Se il predecessore manca in locale, in `full` si usa la sua impronta on-chain; in
  `local` l'esito è `predecessor_missing` (inconclusivo), e le altre anomalie
  strutturali, compresa la firma, restano registrate.
- **L3** solo in `full`. La vista si fissa con `snapshot()` prima delle letture locali.
  ID attesi = richiesta ∩ `1..last_id` ∪ `local_ids(first, last)`. Esiti:
  - impronta on-chain senza blocco locale → `missing_local_block` (anomalia);
  - `rebuilt_hash` diverso → `hash_mismatch` (anomalia);
  - blocco locale oltre `last_id` → `unconfirmed` (inconclusivo).
- **RPC.** Uno snapshot fallito rende L3 inconclusivo (`rpc_unavailable`) per ogni ID
  atteso, conservando L1 e L2. Una caduta a metà ferma le chiamate successive senza
  perdere i confronti già fatti. In `scope: local` non c'è nessuna chiamata RPC.
- **Esclusione e pagine.** L'intero audit gira dentro `AuditStore.audit(mode)`. Gli ID
  locali si leggono a finestre di 1000 fino a `last_id`, più una lettura finale per la
  coda non ancorata; i blocchi si caricano uno alla volta. Un errore di
  lettura locale o la perdita della prenotazione interrompono il rapporto
  (`interrupted`) senza perdere le anomalie già provate.
- **Intervallo vuoto**: copertura zero e L3 inconclusivo, mai "verifica completa".
- **Traccia**: ogni audit, rifiuto o 409 finisce in `AuditTrail` con attore, istante,
  intervallo, esito e `report_id`.

## Schermata `verify/page.mjs`

Contratto del kit: `export function verify(view, ctx, query)`, chiamata da
`shared/shell.mjs`.

- **Senza `ctx.api` (preview del kit):** eventi da `ctx.fixture`, rapporto da
  `shared/model.mjs`, salvato con `ctx.save` e aperto con `ctx.nav`. Lo scenario
  "pending" disabilita il comando; "failed" passa alla verifica diagnostica.
- **Con `ctx.api` (release):** solo API autenticate. Un errore del backend resta
  visibile e non si ricade mai sulle fixture. Il client comune deve offrire
  `ctx.api.get(path)` e `ctx.api.post(path, body)` che restituiscono `{status, data}` e
  inviano cookie e `X-CSRF-Token`; su 401 chiama `ctx.onSessionExpired()` se presente.

Comportamento: filtri fonte/invio/blocco, paginazione da 50, selezione mantenuta tra le
pagine, preselezione del blocco dalla dashboard (`#verify?block_id=N`), contatore,
modalità Locale o Completa con intervallo (fine vuota = intera copertura). Dopo il 200
naviga a `reports?report_id=ID`; su 503 mostra l'esito non salvato e non naviga.
Un timeout non rilancia la richiesta. Tutto il testo passa da `textContent`.

Nota per Domenico: la CSP V2 delle pagine console (`default-src 'none'`) blocca i
moduli; servendo la shell dal backend servono `script-src 'self'`, `style-src 'self'` e
`connect-src 'self'`.

## Integrazione (Domenico)

`git apply docs/v3_audit_log_integration.patch` aggiunge `Container.v3_audit`, registra
il router, include `/api/v3/admin` tra i prefissi console e collega gli adattatori
risolti per nome:

| Branch | Funzione | Variabile |
| --- | --- | --- |
| Database | `app.adapters.persistence.v3_audit:build_audit_store(pool)` | `TRUSTLOG_V3_AUDIT_STORE_FACTORY` |
| Database | `app.adapters.persistence.v3_audit:list_blocks(pool, *, source_id, first, last, offset, limit)` | `TRUSTLOG_V3_LIST_BLOCKS` |
| Database | `app.adapters.persistence.v3_audit:build_report_store(pool)` | `TRUSTLOG_V3_REPORT_STORE_FACTORY` |
| Security | `app.adapters.cryptography.v3_evidence:build_evidence_digest()` | `TRUSTLOG_V3_EVIDENCE_FACTORY` |
| Blockchain | `app.adapters.blockchain.v3_reader:build_chain_reader()` | `TRUSTLOG_V3_CHAIN_READER_FACTORY` |

Finché un adattatore manca, le rotte V3 di verifica rispondono 503 e il resto della
console funziona. Il lettore on-chain si costruisce alla prima verifica completa.
`CycleBusy` può portare il motivo come messaggio (`CycleBusy("audit_running")`):
diventa il campo `reason` del 409.

## Collaudo

```sh
cd backend
python -m pytest -q tests/test_v3_admin_audit.py tests/test_v2_api.py   # 141 passed (comando della guida)
python -m pytest -q tests/test_v3_shared_contract.py                    # 3 passed (kit)
node --test app/static/v3/verify/model.test.mjs     # 10 pass
cd ..
node --test docs/v3-kit/contract-tests.mjs          # 7 pass (kit)
```

Lo smoke test del kit (`docs/v3-kit/browser_smoke.py`) passa con questa schermata.
Sulla suite completa senza PostgreSQL: 336 superati, 2 saltati, 8 falliti; gli 8
falliti sono i test V2 che richiedono il database, identici su `main`.

| Caso della guida | Test |
| --- | --- |
| Audit sano | `TestHealthyAudit` |
| Cancellazione in coda | `test_tail_deletion_missing_local_block_preview_fixture`, `test_last_of_three_deleted_is_detected` |
| RPC interrotto a metà | `test_rpc_interrupted_halfway_keeps_proven_anomaly`, `test_view_invalidated_is_inconclusive` |
| Predecessore mancante | `test_middle_deletion_local_scope_predecessor_missing`, `..._full_scope_uses_onchain_predecessor` |
| Doppio audit / 409 | `TestCoordination`, `test_409_double_audit_and_reason` |
| Accesso anonimo, sessione scaduta o revocata | `test_anonymous_*`, `test_expired_session_401`, `test_revoked_session_401` |
| CSRF errato | `test_wrong_csrf_403` |
| Recupero autorizzato | `test_authorized_recovery_requires_csrf_and_keeps_gate_closed` |
| Selezione vuota, scrittura fallita, L3 inconclusivo | `test_invalid_requests`, `test_report_write_error*`, `TestInconclusive` |
| Formato del kit | `TestKitContract` |
| QAS-4, QAS-5/7, QAS-13 | `TestQasAuditLog` |
| Letture a pagine sotto la stessa esclusione | `test_local_ids_read_in_pages_under_same_cycle` |
| Verifica → report con ID | `test_audit_200_report_id_stable_and_retrievable`, `TestPreview`, prove browser |

### Prova visuale

- `1_`–`6_`: preview col backend reale e dati simulati (`python -m
  app.infrastructure.v3_audit_preview`, `demo-admin` / `trustlog-demo`). Coprono gli
  scenari failed (diagnostica, L3 inconclusivo su #003) e missing (anomalia
  `missing_local_block` su #003), il refresh del report e il telefono a 390 px.
- `7_`, `8_`: la stessa schermata dentro la shell del kit (`http.server` su
  `backend/app/static/v3`), con il rapporto mostrato dalla pagina Report del kit.

### QAS dell'audit-log

| QAS | Evidenza |
| --- | --- |
| 3A / 3B | Blocco ancorato riscritto → `hash_mismatch`; blocco intermedio e ultimo rimossi → `missing_local_block` con `chain_view`; RPC assente → L3 inconclusivo (`TestAnomalies`, `TestInconclusive`). |
| 4 | Blocco non ancorato con firma rimossa → anomalia L2, zero `prepare`/`broadcast` (`test_qas4_…`). |
| 5 | Cinque tentativi a 30 s con orologio simulato, gate chiuso, nessuna nuova registrazione (`test_qas5_…`). |
| 7 | Replica identica a gate chiuso → ricevuta esistente; nuovo invio → 503 (`test_qas5_…` e suite V2). |
| 11 | Gateway, store, digest e lettore simulati iniettati senza modificare caso d'uso e dominio. |
| 12 | Ogni rapporto, anche parziale, ha un esito esplicito per L1, L2 e L3. |
| 13 | Elenco eventi con `declared_admin_id`, `action_type` e legami sorgente/invio/blocco; rapporto con l'account TrustLog (`admin_id`, `checked_by`). |

## Limiti e punti aperti

- `ListEvents` legge tutte le pagine di `list_blocks` per calcolare `total`: adeguato al
  prototipo; con archivi grandi serve un conteggio lato Database.
- `GET /api/v3/admin/reports/{id}` è del branch Blockchain e `GET /api/v3/admin/dashboard`
  del branch Database: nella preview ci sono dei segnaposto.
- Un blocco mai ancorato ed eliminato integralmente può sfuggire alla verifica; il
  limite è scritto in ogni rapporto (`limits`).
