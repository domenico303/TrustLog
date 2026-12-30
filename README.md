# TrustLog Chain (SAPD)

**TrustLog Chain** is a university project (Software Architecture & Pattern Design, Group 43) for tamper-evident administrative audit logging. It combines off-chain encrypted storage (**PostgreSQL 16**) with on-chain integrity anchoring (**Ethereum Sepolia**) behind a **FastAPI** backend built with **Hexagonal Architecture (Ports & Adapters)**.

## What It Does

- **Authenticated Log Acquisition & Idempotency:** Ingests audit events via REST APIs while preventing duplicate submissions using `(source_id, submission_id)`.
- **Confidentiality & Local Integrity:** Encrypts sensitive payloads with **AES-256-GCM** (using canonical metadata as AAD), builds a **Merkle Tree** (`0x00`/`0x01` domain separation), links blocks sequentially via **SHA-256** hash chains, and signs each block hash with **Ed25519**.
- **On-Chain Anchoring & Reconciliation:** Anchors each sequential `block_hash` (committing to the block header, Merkle root, and `prev_hash`) to the `TrustLogAnchor` smart contract on Ethereum Sepolia, with crash-safe retries (`prepare -> save_prepared -> broadcast`) and 2-confirmation anti-reorg checks.
- **Multi-Level Verification & Audit Reports:** Verifies individual records (**L1**), block structure/hash chain/signatures (**L2**), and on-chain anchors (**L3** via read-only `SepoliaChainReader`), detects anomalies including last-block deletion, and stores audit reports in PostgreSQL for the web console.

## Quick Start (Ready-to-Run Demo)

Extract all files into a writable **new** folder. Make sure **Docker** is running and you have an internet connection for the first build (all Python dependencies run inside the container).

Choose one launcher:

| OS | Simulated Gateway (Default) | Ethereum Sepolia (Live) |
| :--- | :--- | :--- |
| **Windows** | `Windows-Simulata.cmd` | `Windows-Sepolia.cmd` |
| **Linux** | `Linux-Simulata.sh` | `Linux-Sepolia.sh` |

- **Windows:** Double-click the `.cmd` file (Docker Desktop with Linux containers).
- **Linux:** Ensure Docker Engine and Docker Compose v2 are running, then run the `.sh` file as a program or in a terminal (enable execute permission if needed).

Each mode uses its own Compose project, PostgreSQL volume, and secrets directory. If an older demo is already using port `8000`, stop it first.

### Demo Data & First Launch

Before opening the browser, the launcher sends four sample submissions through the authenticated API (`pam-demo`):
- `Caricamento iniziale`
- `Test L1`
- `Test L2`
- `Test L3`

Each submission creates 1 block and 2 fictitious company logs. In the **Verification** page, you can filter by the submission name. The launcher waits for each anchor confirmation and safely resumes if interrupted (identical submissions are idempotent).

## Web Console & Credentials

- **Simulated Console:** `http://127.0.0.1:8000/console/`
- **Sepolia Console:** `http://127.0.0.1:8001/console/`
- **API Docs (Swagger UI):** `/docs` (e.g. `http://127.0.0.1:8000/docs`)
- **Username:** `demo-admin`
- **Password:** `DemoAdmin2026!`

## Optional: Live Ethereum Sepolia Setup

Before running in Sepolia mode for the first time:
1. Deploy a dedicated, empty `TrustLogAnchor` contract and prepare an authorized writer wallet funded with test ETH. (Do not share the same contract across two independent databases.)
2. Create a `.env` file in the project root with:
   ```env
   TRUSTLOG_CONTRACT_ADDRESS=0xYourContractAddress
   SEPOLIA_RPC_URL=https://your-sepolia-rpc-url
