# TrustLog — SAPD

TrustLog is a university project for administrative audit logging with an **off-chain** data store and **on-chain** integrity anchoring. The backend follows a **Hexagonal Architecture (Ports & Adapters)**.

## Planned releases

| Release | Goal | Deliverable |
| --- | --- | --- |
| `v0.1.0` | Basic working system | API + PostgreSQL + basic web interface: create, list and inspect audit logs |
| `v0.2.0` | Confidentiality and local integrity | AES-256-GCM, SHA-256 / hash chain, tamper detection |
| `v0.3.0` | External integrity proofs | Batches, Merkle root, blockchain anchoring, transaction reference |
| `v1.0.0` | Integrated product | Multi-level verification, dashboard, error handling and end-to-end tests |

**Status:** this repository scaffold contains *contracts only*. It does **not** yet encrypt log data, validate integrity, capture database queries or anchor anything on-chain. Do not treat it as a secure auditing product until implementations and tests are completed.

## Repository layout

```text
backend/
  app/
    domain/                    # Domain models, rules
    application/
      ports/                   # Abstract service interfaces
      use_cases/               # Application orchestration
    adapters/
      api/                     # HTTP/API adapter
      persistence/             # PostgreSQL adapter
      cryptography/            # AES-GCM / hash / Merkle adapters
      blockchain/              # On-chain adapter
    infrastructure/            # Configuration, dependency injection
  tests/
frontend/                      # Web client (planned: React + Vite)
database/
  migrations/                  # SQL migrations
  views/                       # SQL views
blockchain/
  contracts/                   # Smart contracts
  scripts/                     # Deployment scripts
  tests/
docs/                          # Architecture and collaboration guidelines
scripts/
```

## Team ownership (primary responsibility)

- `feature/database`: SQL schema, migrations, repository adapter, SQL views.
- `feature/audit-log`: domain/use cases, REST API and **frontend** (coordinate interface contracts).
- `feature/security`: encryption, hashing/hash chain, Merkle calculation and verification.
- `feature/blockchain`: smart contracts, anchoring adapter and blockchain verification.

All contributors may need to edit shared **ports** and domain models. Agree on interfaces before making breaking changes.

## First development steps

1. Merge this scaffold into `main` without overwriting existing project files.
2. Review `docs/ARCHITECTURE.md` and `docs/CONTRIBUTING.md` together.
3. Agree on an audit event schema and the exact application port contracts.
4. Build the **v0.1.0** end-to-end vertical slice: API → use case → PostgreSQL → UI.
5. Add security and blockchain implementations only in later releases, keeping ports stable.

## Local environment

The V1 environment is defined in `compose.yaml` at the repository root: `db` (PostgreSQL 16, owned by `feature/database`) and `backend` (FastAPI, owned by `feature/audit-log`). The database password is a Docker secret read from `secrets/db_password.txt`, which is git-ignored and must be created locally on each machine. Write it as a single line; one final line ending (LF or CRLF) is removed and gives the same password in PostgreSQL and in the backend. The backend refuses a secret that still contains line breaks after the final one is removed (e.g. an extra empty line), because PostgreSQL would store a different password.

```sh
docker compose config --quiet
docker compose up --build -d
docker compose ps                 # db must be "healthy"
```

With `APP_ENV=development` the backend exposes the test route `POST /test/submissions`; the API documentation is at <http://127.0.0.1:8000/docs>. The V1 integration check and its results are recorded in `docs/v1_demo.md`. Use `docker compose logs db backend` to diagnose startup errors and `docker compose down` to stop the services while keeping the data volume.

### Backend tests

From `backend/`, with Python 3.12:

```sh
python -m venv .venv
source .venv/bin/activate         # PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m pytest
```

The use-case and API tests use in-memory test doubles and do not need PostgreSQL.

## Quick start for evaluation (Docker)

### Prerequisites
- **Docker Desktop** installed and **running** before starting the project.
- **PowerShell** on Windows (PostgreSQL and the backend run inside Docker containers).

### 1. Start the stack
From the repository root (`TrustLog`), run:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start_demo.ps1
```

The script generates missing local secret files under `secrets/` (without overwriting existing files or database data), starts the `db` and `backend` containers (`compose.yaml` + `compose.sepolia.yaml`), applies database migrations on `trustlog`, and ensures the demo administrator account is ready.

### 2. Access the web console and credentials
Open your browser at:

- **Web Console**: `http://127.0.0.1:8000/console/``
- **API Docs (Swagger)**: `[http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)``

Sign in with the demo administrator credentials:
- **Username**: `demo-admin`
- **Password**: `DemoAdmin2026!`

### 3. Stop the stack
To stop the containers while preserving local secrets and database data:

```powershell
docker compose -f compose.yaml -f compose.sepolia.yaml down
```
