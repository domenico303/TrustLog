# TrustLog Chain V3 — Lettura verificabile (`ChainReader`) e riconciliazione

Verbale tecnico e risultati verificati per il branch `feature/blockchain-v3` (base kit V3 `fd4a736`, Guida Operativa V3 pp. 5, 9–11).

## 1. Componenti consegnati

- **Lettore on-chain V3 (sola lettura)**: `backend/app/adapters/blockchain/v3_reader.py`
  - `SepoliaChainReader` implementa `app.application.ports.v3.ChainReader` (`snapshot() -> ChainView`, `hash_at(view, block_id) -> bytes | None`).
  - Factory di integrazione: `app.adapters.blockchain.v3_reader.build_chain_reader() -> ChainReader`.
  - **Zero chiavi di firma / zero scritture**: non legge né accetta `SEPOLIA_PRIVATE_KEY` e non esegue chiamate mutative.
  - **Zero I/O RPC all'avvio**: se la configurazione RPC o l'indirizzo del contratto mancano all'avvio, `build_chain_reader()` restituisce un lettore degradato (`_DegradedChainReader`) che solleva `ChainViewInconclusiveError` solo durante le chiamate L3, lasciando pienamente utilizzabili login, consultazione locale e audit parziali.
  - **Vista fissata con 2 conferme**: calcola `height = head - (required_confirmations - 1)` (con `2` conferme → `H = head - 1`, blocco incluso nel conteggio), fissa `block_ref` (hash del blocco Ethereum ad altezza `H`), verifica `chain_id == 11155111`, presenza del bytecode e `CONTRACT_VERSION() == "2.0.0"`, e legge `lastAnchoredId()` e `readHash(block_id)` alla stessa altezza storica `block_identifier=H`.
  - **Stabilità della vista**: ricontrolla `block_ref` prima e dopo le letture storiche; qualsiasi cambio di riferimento (reorg), stato storico pruned (`missing trie node`) o timeout RPC produce `ChainViewInconclusiveError` (distinto da `hash_mismatch`).
- **Test automatici V3**:
  - `backend/tests/test_v3_chain_reader.py` (provider deterministico con stato versionato per altezza + test live volontario read-only sul contratto demo).
  - `backend/tests/test_v3_reconciliation.py` (integrazione `AnchorWorker` V2 + `SepoliaAnchorGateway` V2 contro provider deterministico).
- **API e schermata UI Report**:
  - `backend/app/adapters/api/v3_reports.py` (`GET /api/v3/admin/reports`, `GET /api/v3/admin/reports/{report_id}`, `GET /api/v3/admin/blocks` — zero chiamate RPC e zero chiamate al worker).
  - `backend/app/static/v3/reports/page.mjs` (riepilogo blocchi confermati, storico verifiche paginato, dettaglio report con L1/L2/L3, copertura, link pubblico Etherscan e compatibilità preview).
  - `backend/tests/test_v3_reports.py` (test HTTP e di servizio su app FastAPI di test isolata).

## 2. Riconciliazione e casi di guasto verificati (`test_v3_reconciliation.py`)

| Caso verificato (QAS-5 / QAS-10) | Comportamento osservato | Esito |
|---|---|---|
| Ricevuta persa dopo broadcast (timeout su `get_transaction_receipt`) | Il worker schedula retry a +30s; al ciclo successivo riconcilia lo stesso `PreparedTx` (`tx_hash`, `nonce=0`), zero nuove pubblicazioni, conferma dopo 2 conferme e riapre il gate | `PASSED` |
| Riavvio dopo `prepare` (prima che il broadcast arrivi al nodo) | Il nuovo worker trova `job.prepared`, ritrasmette gli stessi byte firmati (`raw_tx`, `nonce=0`), 1 solo ancoraggio valido on-chain | `PASSED` |
| Transazione pendente (1 conferma < profondità 2) | Il worker resta `pending` senza consumare tentativi (`attempts=0`), gate chiuso; alla 2ª conferma chiude `confirmed` e riapre il gate | `PASSED` |
| ID già ancorato con hash uguale | Con `job.prepared` riconcilia e conferma senza nuove tx; senza `job.prepared` il worker sospende in sicurezza (`onchain:anchored_without_recorded_attempt`) senza sovrascrivere, e `gateway.reconcile` conferma il match | `PASSED` |
| ID già ancorato con hash diverso (conflitto) | Il worker sospende (`onchain:hash_mismatch`), gate chiuso, 0 chiamate `eth_sendRawTransaction`; `gateway.reconcile` solleva `AnchorConflictError` | `PASSED` |
| Ritardo / duplicazione risposte RPC (`already known`, `nonce too low`, lease scaduto) | Gestione idempotente senza nuove scritture valide; al massimo 1 ancoraggio valido per ID | `PASSED` |

## 3. Comando read-only e verifica live sul contratto demo V2

Nessun nuovo deploy richiesto: si riusa il contratto demo V2 (`0x320b9aF38c66a9c10C103d11Df464964150cBe15`, rete Ethereum Sepolia `chain_id = 11155111`).

### Comando read-only (da `backend/`, nessuna chiave privata richiesta)

```bash
TRUSTLOG_RUN_V3_SEPOLIA_DEMO=1 \
SEPOLIA_RPC_URL_FILE=../secrets/sepolia_rpc.txt \
python -m pytest -ra -s tests/test_v3_chain_reader.py -k test_live_v3_reader_on_demo_contract
```

*(Su Windows PowerShell con `SEPOLIA_RPC_URL` impostata: `$env:TRUSTLOG_RUN_V3_SEPOLIA_DEMO="1"; py -3.12 -m pytest -ra -s tests/test_v3_chain_reader.py -k test_live_v3_reader_on_demo_contract`.)*

### Riferimento osservato su Ethereum Sepolia (`2026-12-03`)

| Campo | Valore osservato |
|---|---|
| Rete / Chain ID | `Ethereum Sepolia / 11155111` |
| Contratto demo | `0x320b9aF38c66a9c10C103d11Df464964150cBe15` |
| Altezza vista confermata (`H = head - 1`) | `12264004` |
| Hash blocco Ethereum di riferimento (`block_ref`) | `0x664c32efbf7a15be791ddcb72e6608a47021baaad8ac506c90d0cb8e8b1e2a71` |
| `lastAnchoredId` alla vista `H` | `1` |
| `block_id` verificato | `1` |
| Hash letto (`hash_at(view, 1)`) | `0xa7f77a19746b6e9240b26b62c2b37a9cc962e4e2ed8e89401c54a099928427f0` (coincidente byte per byte con `docs/v2_demo.md`) |

## 4. Comandi di collaudo offline del branch

```bash
# Da backend/
python -m pytest -q tests/test_v3_chain_reader.py tests/test_v3_reconciliation.py tests/test_v3_reports.py

# Dalla radice (contratto Solidity + gateway V1/V2 + kit condiviso V2)
python blockchain/scripts/verify_blockchain_v2.py

# Dalla radice (contratti JS + Python del kit V3)
node --test docs/v3-kit/contract-tests.mjs
```
