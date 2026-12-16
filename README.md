# TrustLog - SAPD

**TrustLog** is a university project for tamper-evident administrative audit logging combining **off-chain** encrypted storage (PostgreSQL 16) with **on-chain** integrity anchoring (Ethereum Sepolia). The backend uses **FastAPI** with a **Hexagonal Architecture (Ports & Adapters)**.

## What the project does

- **Authenticated Log Acquisition & Idempotency**: ingests audit events via REST APIs while preventing duplicate submissions.
- **Confidentiality & Local Integrity**: encrypts sensitive payloads with **AES-256-GCM**, signs evidence artifacts, and links records sequentially via **SHA-256** hash chains.
- **Batching & On-Chain Anchoring**: groups audit blocks into **Merkle trees** and anchors Merkle roots onto **Ethereum Sepolia**, tracking transaction status, retries, and reconciliation.
- **Multi-Level Verification & Audit Reports**: verifies records, hash-chained blocks, and on-chain anchors, detects anomalies, and provides audit reports via the web console.

## Repository structure

```
text
TrustLog/
|-- backend/app/               # domain, application (ports, use_cases), adapters (api, persistence, cryptography, blockchain), infrastructure
|-- backend/tests/             # unit and integration tests
|-- database/                  # SQL migrations and views
|-- blockchain/                # smart contracts, deployment scripts, and contract tests
|-- docs/                      # architecture and project documentation
|-- scripts/                   # init_demo_secrets.py, migrate_v3.py, start_demo.ps1
|-- compose.yaml               # base Docker Compose stack (PostgreSQL 16 + FastAPI)
|-- compose.sepolia.yaml       # Sepolia overlay configuration
```

## How to start (Evaluation / Demo)

### Prerequisites
- **Docker Desktop** installed and **running** before starting the stack.
- **PowerShell** on Windows (PostgreSQL 16 and FastAPI run inside Docker containers).

### 1. Start the stack
From the repository root (
`
TrustLog
`
), run:

```
powershell
`
powershell -ExecutionPolicy Bypass -File .\scripts\start_demo.ps1
`
```

This script generates missing local secrets under 
`
secrets/
`
 (without overwriting existing secrets or database data), starts 
`
db
`
 and 
`
backend
`
 via 
`
compose.yaml
`
 and 
`
compose.sepolia.yaml
`
, applies migrations on 
`
trustlog
`
, and verifies the demo admin account and 
`
/console/
`
.

### 2. Web console and credentials
- **Web Console**: 
`
http://127.0.0.1:8000/console/
`
- **API Docs**: 
`
http://127.0.0.1:8000/docs
`
- **Username**: 
`
demo-admin
`
- **Password**: 
`
DemoAdmin2026!
`

### 3. Stop the stack

```
powershell
`
docker compose -f compose.yaml -f compose.sepolia.yaml down
`
```
