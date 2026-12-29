# TrustLog - SAPD

**TrustLog** is a university project for tamper-evident administrative audit logging combining **off-chain** encrypted storage (PostgreSQL 16) with **on-chain** integrity anchoring (Ethereum Sepolia). The backend uses **FastAPI** with a **Hexagonal Architecture (Ports & Adapters)**.

## What the project does

- **Authenticated Log Acquisition & Idempotency**: ingests audit events via REST APIs while preventing duplicate submissions (`(source_id, submission_id)`).
- **Confidentiality & Local Integrity**: encrypts sensitive payloads with **AES-256-GCM** (with canonical metadata as AAD), builds a **Merkle Tree** (`0x00`/`0x01` domain separation), links blocks sequentially via **SHA-256** hash chains, and signs each block hash with **Ed25519**.
- **On-Chain Anchoring & Reconciliation**: anchors each sequential `block_hash` (committing to the block header, Merkle root, and `prev_hash`) onto `TrustLogAnchor` on **Ethereum Sepolia**, tracking transaction status, crash-safe retries (`prepare -> save_prepared -> broadcast`), and 2-confirmation anti-reorg checks.
- **Multi-Level Verification & Audit Reports**: verifies records (L1), block structure/chain/signatures (L2), and on-chain anchors (L3 via read-only `SepoliaChainReader`), detects anomalies including last-block deletion, and persists audit reports in PostgreSQL for the web console.

## Repository structure

```text
TrustLog/
|-- backend/app/               # domain, application (ports, use_cases), adapters (api, persistence, cryptography, blockchain), infrastructure
|-- backend/tests/             # unit and integration tests
|-- database/                  # SQL migrations (001..004) and views
|-- blockchain/                # Solidity smart contract, Hardhat tests, deployment & live verification scripts
|-- docs/                      # architecture, module reports, and v3_release.md
|-- scripts/                   # init_demo_secrets.py, migrate_v2.py, migrate_v3.py, start_demo.ps1, start_demo.sh
|-- compose.yaml               # base Compose stack (PostgreSQL 16 + FastAPI)
|-- compose.simulated.yaml     # default demo overlay (simulated blockchain gateway, zero Sepolia keys needed)
|-- compose.sepolia.yaml       # optional live Ethereum Sepolia overlay
```

## How to start (Evaluation / Demo)

### Demo pronta con quattro avvii

Estrai tutti i file in una cartella scrivibile. Scegli un solo launcher:

| Sistema | Gateway simulato | Ethereum Sepolia |
| --- | --- | --- |
| Windows | Windows-Simulata.cmd | Windows-Sepolia.cmd |
| Linux | Linux-Simulata.sh | Linux-Sepolia.sh |

Windows: doppio clic (Docker Desktop con container Linux). Linux: Docker Engine e Docker
Compose v2 attivi e accessibili al tuo utente; dal gestore file scegli «Esegui come programma»
o «Esegui nel terminale». Se necessario abilita il permesso di esecuzione dalle proprietà.
Sul PC servono Docker e una connessione per il primo build; i componenti Python sono nel container.

Ogni combinazione ha un progetto Compose, un volume PostgreSQL e una directory di segreti dedicati.
Estrai in una cartella nuova. Le installazioni precedenti restano separate. Se la vecchia demo
occupa la porta 8000, fermala prima di aprire la simulata. Console su 127.0.0.1:8000 (simulata)
o 127.0.0.1:8001 (Sepolia), percorso /console/. Credenziali demo: demo-admin / DemoAdmin2026!.

Al primo avvio, prima di aprire il browser, il launcher invia quattro caricamenti tramite
l'API autenticata: Caricamento iniziale, Test L1, Test L2, Test L3. Ogni invio produce un
blocco e due log aziendali di esempio. Le aziende sono fittizie e passano tutte dalla sorgente
autenticata pam-demo. Nella pagina Verifica filtra il campo Invio per il nome del caricamento.
Il launcher attende la conferma di ciascun ancoraggio. Se viene interrotto può riprendere:
gli invii identici sono idempotenti. Dopo il completamento un indicatore nel database evita
di ripristinare dati modificati durante le prove. Il gateway simulato mantiene il proprio
riferimento in un volume separato.

**Configurazione una tantum per Sepolia.** Su ogni installazione indipendente prepara un
contratto TrustLogAnchor dedicato, vuoto per un database nuovo, e il wallet writer autorizzato
con ETH di test. Non usare lo stesso contratto con due database indipendenti. Nella cartella del
progetto crea un file .env con TRUSTLOG_CONTRACT_ADDRESS= seguito dall'indirizzo del tuo contratto.
Puoi impostare anche SEPOLIA_RPC_URL. Inserisci la chiave privata del solo writer di test in
secrets/sepolia_private_key.txt sul computer locale. Non distribuire questa chiave.
Ogni prima inizializzazione live genera quattro ancoraggi reali su testnet e attende le conferme.
Se una transazione fallisce o l'RPC non risponde, il launcher segnala il problema.

### Avvio da terminale e compatibilità
- **Docker** (Docker Desktop on Windows/macOS, or Docker Engine / Podman with `podman-compose` + `podman-docker` on Linux) running before starting the stack.
- Per Windows e Linux con Docker Compose gli script standard richiamano i launcher descritti sopra. Soltanto i percorsi legacy macOS/Podman usano Python 3.12 locale con cryptography.

### 1. Start the stack (default: simulated blockchain gateway)
This default mode runs **real PostgreSQL 16**, **real AES-256-GCM / Merkle / Ed25519 cryptography**, and the **full V3 Web Console**, using a simulated blockchain gateway so it works out of the box on any device without Ethereum private keys.

- **Windows (PowerShell):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\start_demo.ps1
  ```
- **Linux / macOS (Bash):**
  ```bash
  chmod +x scripts/start_demo.sh
  ./scripts/start_demo.sh
  ```

Each startup script generates only missing local secrets under `secrets/` (never overwriting existing secrets or DB data), starts `db` and `backend`, applies migrations `001..004` on `trustlog`, ensures the demo admin account exists, and verifies `/console/`.

### 2. Optional: live Ethereum Sepolia mode
To anchor and verify against real Ethereum Sepolia (`compose.sepolia.yaml`), place the authorized wallet private key in `secrets/sepolia_private_key.txt` (never commit secrets!) and run:

- **Windows (PowerShell):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\start_demo.ps1 -Sepolia
  ```
- **Linux / macOS (Bash):**
  ```bash
  ./scripts/start_demo.sh --sepolia
  ```

### 3. Web console and credentials
- **Web Console**: `http://127.0.0.1:8000/console/`
- **API Docs (Swagger UI)**: `http://127.0.0.1:8000/docs`
- **Username**: `demo-admin`
- **Password**: `DemoAdmin2026!`

### Arresto

In Docker Desktop ferma il progetto trustlog-windows-simulated o trustlog-windows-sepolia.
Su Linux i nomi corrispondenti sono trustlog-linux-simulated e trustlog-linux-sepolia.
In modalità Sepolia i volumi vengono conservati per riutilizzare i dati al successivo avvio. In modalità simulata, invece, ogni avvio ricrea un ambiente pulito, eliminando i log, i blocchi e gli ancoraggi simulati precedenti.
