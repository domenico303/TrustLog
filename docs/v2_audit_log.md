# TrustLog V2 · verbale feature/audit-log

Consegna per Domenico (integration/v2). I percorsi `app/` e `tests/` sono relativi a `backend/`.

Base: `main` (V1, 124 test), più i quattro file del kit V2. Il branch `feature/audit-log` va prima allineato con `git merge origin/main`, come indicato nella guida. La V1 di audit-log non contiene Dockerfile, compose e adapter V1 di database, che sono solo su main.

## Esito dei test

Ambiente: Linux, Python 3.12.3, venv creato da `requirements-dev.txt` (pytest 9.2.0), nessun Docker. Repository ottenuto applicando le due patch a main. Prove eseguite il 1° dicembre 2026.

| Prova | Comando (da `backend/`) | Esito osservato |
|---|---|---|
| Controlli di base del kit | `python -m unittest discover -s tests -p test_v2_shared_contract.py -v` | `Ran 3 tests … OK` |
| Test della guida per audit-log (pag. 7) | `python -m pytest -ra tests/test_v2_api.py` | `77 passed` |
| Suite completa con PostgreSQL 16 locale su `trustlog_test` (migrazione 001) | `python -m pytest -ra` con `PGHOST`/`PGPORT`/`PGUSER`/`PGPASSWORD`/`PGDATABASE=trustlog_test` | `235 passed, 0 skipped` |

Dettaglio della suite completa:

| File | Esito |
|---|---|
| V1: `test_acquisition_api.py`, `test_blockchain_gateway_contract.py`, `test_bootstrap.py`, `test_evidence_format.py`, `test_postgres_audit_log_repository.py`, `test_register_log.py` | 51 + 5 + 21 + 2 + 1 + 44 = **124 passed**, come la baseline di `docs/v1_demo.md` |
| kit V2: `test_v2_shared_contract.py` | 3 passed |
| `test_v2_api.py` | 77 passed |
| `test_v2_anchor_worker.py` | 16 passed |
| `test_v2_bootstrap.py` | 15 passed |

Senza PostgreSQL si deseleziona il solo test V1 sul database (`--deselect tests/test_postgres_audit_log_repository.py`): `234 passed`.

Unico warning: Starlette segnala che `TestClient` preferisce `httpx2`. È lo stesso warning della V1 e non incide sugli esiti.

Non eseguiti qui, quindi aperti per integration/v2:

- `docker compose config` e l'avvio dello stack;
- i test con gli adapter reali di database (`PostgresAdminStore`, `PostgresBlockStore`, `PostgresAnchorStore`), security e blockchain;
- la demo di pag. 12 su Sepolia.

### Esiti richiesti dalla guida (`tests/test_v2_api.py`)

| Caso | Esito | Scritture |
|---|---|---|
| login valido, logout con revoca, riuso del cookie dopo logout | 303 → /admin; poi 303 → /login e 401 su API | — |
| accesso anonimo a /admin, /admin/blocks/{id}, API admin | 303 → /login, 401 | — |
| password errata, login inesistente, account disattivato | 401 con lo stesso messaggio generico | — |
| 6° tentativo fallito entro 15 min | 429 + Retry-After | — |
| token sorgente assente o errato | 401 + `WWW-Authenticate: Bearer` | 0 |
| source_id di un'altra sorgente | 403 | 0 |
| corpo invalido (campi, fuso, formato del timestamp, ID duplicati, ordine, tipi, NUL, surrogati, >1000 eventi) | 422 | 0 |
| nuovo invio | 201, `anchor_status: pending` | 1 blocco |
| replica identica, anche a gate chiuso e con un offset diverso per lo stesso istante | 200 con stato corrente | 0 |
| stessa chiave, contenuto diverso | 409 | 0 |
| nuovo invio a gate chiuso | 503 + `Retry-After: 30` | 0 |
| errore forzato a metà persistenza | 500 senza ricevuta; l'ID 1 viene riusato al tentativo successivo | 0 |
| rotta V1 `/test/submissions` | assente con `APP_ENV=production`, presente solo in development | — |

## File del branch

| File | Ruolo |
|---|---|
| `app/main.py` | V1 esteso: rotte V2 sempre registrate e componenti V2 costruiti nel lifespan (`app.state.v2`), come `register_log`. Avvio e arresto del worker. Header di sicurezza: CSP restrittiva solo sulle pagine della console, così `/docs` continua a funzionare. Rotta V1 solo con `APP_ENV=development` |
| `app/infrastructure/bootstrap.py` | V1 esteso. `read_secret`, `pg_connection_kwargs` e `open_pool` restano invariati (aggiunto solo `max_size`). Nuovi `V2Settings`, `postgres_ports()`, `build_v2_components()`. `build_container()` costruisce V1 (solo in development) e V2 sullo stesso pool |
| `app/application/use_cases/v2_acquisition.py` | `SubmitSubmissionV2`: `find()` prima di `reserve_next()` dentro `with store.acquisition() as tx:`; ricevuta restituita dopo l'uscita dal `with` |
| `app/application/use_cases/v2_admin_auth.py` | login Argon2id, sessione opaca (nel DB solo SHA-256 del token), rotazione al login, limite dei tentativi, logout con revoca |
| `app/application/use_cases/v2_anchor_worker.py` | `AnchorWorker` e `WorkerLoop` (thread nel processo backend) |
| `app/application/use_cases/v2_integrity.py` | verifica L1/L2 con `expected_prev_hash` da `store.load(id-1)`; console e recupero |
| `app/application/use_cases/v2_audit_trail.py` | traccia di chi avvia login, verifica e recupero, quando e con quale esito |
| `app/adapters/api/v2_acquisition.py` | `POST /api/v2/submissions` |
| `app/adapters/api/v2_admin.py` | `GET /login`, `POST /auth/login`, `POST /auth/logout`, `GET /admin`, `GET /admin/blocks/{id}`, `POST /admin/recover`, API JSON `/api/v2/admin/...` |
| `app/adapters/api/v2_context.py` | `V2Components`, credenziale della sorgente, politica dei cookie |
| `app/infrastructure/create_admin.py` | comando create-admin |
| `app/infrastructure/passwords.py` | Argon2id (argon2-cffi, profilo RFC 9106 low-memory) |
| `app/infrastructure/simulated.py` | doppi in memoria con le semantiche concordate (solo test e `TRUSTLOG_ADAPTERS=simulated`) |
| `tests/test_v2_api.py`, `tests/test_v2_anchor_worker.py`, `tests/test_v2_bootstrap.py`, `tests/v2_support.py` | test |
| `backend/Dockerfile` | come V1, più output non bufferizzato (log di audit immediati) e `--proxy-headers` |
| `backend/requirements.txt` | pin V1 invariati; aggiunti python-multipart, argon2-cffi, cryptography, web3 |
| `backend/requirements-dev.txt` | nuovo (il README lo citava già): pytest, httpx |
| `compose.yaml` | backend in profilo V2 (`APP_ENV=production`), variabili `TRUSTLOG_*`, secret `source_api_key` |
| `docs/v2_submission.json` | copia della fixture del kit (un test verifica che coincidano) |

I quattro file del kit e tutti gli altri file V1 sono invariati.

## Collegamento nel bootstrap

```python
from app.adapters.persistence.v2 import PostgresAdminStore
from app.adapters.persistence.v2_blocks import PostgresBlockStore
from app.adapters.persistence.v2_anchors import PostgresAnchorStore
```

`postgres_ports()` costruisce le tre classi sullo stesso `ConnectionPool` (`max_size=10`: richieste HTTP più il thread del worker). Gli import sono dentro la funzione, quindi la raccolta dei test non richiede il branch database.

Security e blockchain sono caricati da factory senza argomenti, configurabili:

- `TRUSTLOG_EVIDENCE_FACTORY`, default `app.adapters.cryptography.v2:build_evidence_service` → `EvidenceService`;
- `TRUSTLOG_GATEWAY_FACTORY`, default `app.adapters.blockchain.sepolia:build_anchor_gateway` → `AnchorGateway`.

Se nei loro branch i nomi sono diversi, basta cambiare la variabile in `compose.yaml`. Se la factory manca, l'avvio si ferma con `ConfigurationError: factory not available`.

## Worker di ancoraggio

1. `claim_due(now)`: lease di 60 s; i tentativi non aumentano.
2. `load(block_id)` e verifica L1 + L2 (predecessore da `load(id-1)`, oppure 32 zeri). Su anomalia viene chiamato `suspend(job, "integrity:<codici>")` e non parte nessuna pubblicazione.
3. `read_hash(block_id)`: se il valore on-chain è diverso → `suspend("onchain:hash_mismatch")`.
4. Lavoro senza `job.prepared`: `prepare()` → **`save_prepared()`** → `broadcast()` → `mark_broadcast()`.
   Lavoro con `job.prepared` (riavvio o worker successivo): `status(tx_hash)`. Con `confirmed` finalizza; con `failed` chiama `suspend("tx:reverted")`; con `pending` ritrasmette gli stessi byte firmati (stesso nonce, stesso tx_hash).
5. Attende le conferme interrogando `status()` ogni `TRUSTLOG_WORKER_POLL` secondi finché il lease è valido (al massimo 45 s), senza lock SQL.
6. Rilegge `read_hash` e chiama `confirm(job, tx_hash)` solo se il valore coincide byte per byte con `block_hash`. È `confirm` a riaprire il gate.
7. Errore transitorio (RPC, timeout) → `retry_at(job, now + 30 s, "transient:<tipo>")`; al quinto, AnchorStore porta il lavoro a failed.
8. Una tx ancora `pending` a fine finestra **non** chiama `retry_at` e non consuma tentativi: il lavoro torna dovuto alla scadenza del lease.
9. Con `StaleClaim` su qualunque mutazione il ciclo si ferma senza altre scritture.

Casi testati:

- interruzione dopo il broadcast e prima del salvataggio dell'esito: il riavvio riconcilia la stessa tx senza nuovi blocchi;
- quinto insuccesso → failed, con gate chiuso;
- intervallo di 30 s tra i tentativi;
- lease perso;
- record alterato (L1);
- record riscritto con digest aggiornato (L2);
- firma mancante;
- hash on-chain discordante;
- revert.

Sui dati alterati il numero di broadcast resta zero.

## Configurazione e avvio (nessun valore segreto)

| Variabile | Valore demo |
|---|---|
| `APP_ENV` | `production` |
| `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` | come V1 |
| `DB_PASSWORD_FILE` | default `/run/secrets/db_password` (come V1) |
| `TRUSTLOG_SOURCE_ID` | `pam-demo` |
| `TRUSTLOG_SOURCE_API_KEY_FILE` | default `/run/secrets/source_api_key` |
| `TRUSTLOG_ADAPTERS` | `postgres` (`simulated` solo con `APP_ENV=development`) |
| `TRUSTLOG_EVIDENCE_FACTORY`, `TRUSTLOG_GATEWAY_FACTORY` | vedi sopra |
| `TRUSTLOG_WORKER` | `on` |
| `TRUSTLOG_WORKER_INTERVAL`, `TRUSTLOG_WORKER_POLL` | default `5`, `5` (secondi) |
| `TRUSTLOG_SESSION_TTL_MINUTES` | default `480` |
| `TRUSTLOG_COOKIE_SECURE` | `true` (`false` solo con `APP_ENV=development`) |

Nuovo secret `secrets/source_api_key.txt`: una riga di almeno 32 caratteri, letta con le stesse regole di `db_password`. Va generato con un generatore crittografico:

```powershell
py -3.12 -c "import secrets; open('secrets/source_api_key.txt','w').write(secrets.token_urlsafe(32))"
```

Avvio dalla radice, dopo l'integrazione di database, security e blockchain:

```powershell
docker compose config --quiet
docker compose up --build -d
docker compose exec backend python -m app.infrastructure.create_admin --login demo-admin
docker compose ps
```

create-admin chiede la password due volte (minimo 12 caratteri) e salva solo l'hash Argon2id. La console è su `http://127.0.0.1:8000/login`.

Invio della fixture:

```powershell
$key = (Get-Content -Raw secrets\source_api_key.txt).TrimEnd("`r","`n")
curl.exe -i -X POST http://127.0.0.1:8000/api/v2/submissions -H "Authorization: Bearer $key" -H "Content-Type: application/json" --data-binary "@docs/v2_submission.json"
```

### Profilo locale e TLS

La credenziale della sorgente deve viaggiare su HTTPS. L'app non termina TLS: in produzione va dietro un reverse proxy HTTPS (uvicorn gira con `--proxy-headers`). La demo resta sul loopback `127.0.0.1:8000`.

Il cookie di sessione è `HttpOnly` e `SameSite=Strict`; con `TRUSTLOG_COOKIE_SECURE=true` è anche `Secure`. Chrome e Firefox accettano cookie `Secure` su `http://localhost` e `http://127.0.0.1`. Se il browser li rifiutasse, per il profilo locale usa `APP_ENV=development` con `TRUSTLOG_COOKIE_SECURE=false`.

### Sviluppo senza Docker e senza gli altri branch

```powershell
cd backend
$env:APP_ENV="development"; $env:TRUSTLOG_ADAPTERS="simulated"; $env:TRUSTLOG_COOKIE_SECURE="false"
$env:TRUSTLOG_SOURCE_API_KEY_FILE="..\secrets\source_api_key.txt"
$env:TRUSTLOG_DEV_ADMIN="demo-admin"; $env:TRUSTLOG_DEV_ADMIN_PASSWORD_FILE="..\secrets\dev_admin_password.txt"
python -m uvicorn app.main:app --port 8000
```

Prova eseguita così con `uvicorn app.main:app`:

- invii: 201 → 200 → 503 → (worker) 201 per il blocco 2;
- `/docs`: 200;
- login: 303;
- `/admin`: blocco 1 confermato con tx_hash e valore on-chain coincidente, blocco 2 pending, L1/L2 OK.

## Punti aperti / da confermare

1. **`BlockStore.load` su ID inesistente**: assumo che sollevi `LookupError`, quindi anche `KeyError`. Serve alla console per elencare i blocchi da 1 in avanti e per il 404.
2. **tx_hash in pagina dopo un riavvio**: la baseline non ha una lettura dello stato di ancoraggio. La console usa `anchor_info(block_id)` se `PostgresAnchorStore` la espone, con i campi `status`, `tx_hash`, `attempts` e `reason`. Altrimenti mostra quanto osservato dal worker nel processo corrente: per i blocchi già confermati questa informazione si perde al riavvio. Il valore on-chain viene comunque riletto da `read_hash`.
3. **Recupero di un lavoro failed**: il recupero amministrativo esegue un ciclo immediato di riconciliazione e lo registra. Per rimettere in coda un lavoro failed sullo stesso blocco serve un metodo nuovo (es. `AnchorStore.reopen(block_id)`), quindi una versione del contratto.
4. **`broadcast` idempotente**: il worker ritrasmette gli stessi byte quando lo stato è `pending` o sconosciuto. `sepolia.py` deve restituire il tx_hash anche quando il nodo risponde «already known» o «nonce too low» per la stessa transazione.
5. **Riclaim dei pending**: il worker si basa sul fatto che `claim_due` riprenda un lavoro pending con lease scaduto.
6. **Traccia delle operazioni amministrative**: oggi è una riga JSON sul logger `trustlog.audit` (stdout del container) più le ultime 200 voci in pagina. Per renderla durevole servono una tabella e una porta.
7. **Validazione dell'ordine**: oltre ai campi, l'API rifiuta con 422 gli `event_id` duplicati nello stesso invio e i timestamp decrescenti (quelli uguali sono ammessi). Il formato del timestamp è lo stesso della rotta V1, con offset obbligatorio e al massimo 6 decimali.
8. **Account duplicato in create-admin**: l'errore di unicità di `PostgresAdminStore` non è tradotto in un messaggio dedicato.
9. **web3 e cryptography**: i pin (8.0.0, 50.0.2) vanno allineati alle versioni usate da blockchain e security.
10. **Rotta V1 in development**: con `APP_ENV=development` e PostgreSQL resta disponibile `/test/submissions` sulle tabelle V1. Da verificare che la migrazione 002 non la renda incompatibile, oppure da non usare dopo la 002.
