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

The existing `docker-compose.yml`, PostgreSQL configuration, and SQL migrations in your project must be **preserved**. This starter intentionally does not replace or create a Compose file, because your current setup may already be working.

Do not commit real `.env` files, private keys, credentials or production logs. Create environment-specific configuration locally from `.env.example` only if needed.
