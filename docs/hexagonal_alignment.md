# TrustLog Chain — implementation notes after the V3 refactoring

Baseline: 9bfc27a. This change follows the logical view in sections 4.4.5–4.4.6
of the final report. Historical test counts and measurements refer to the earlier builds.

| Logical responsibility | Production implementation under backend/app |
| --- | --- |
| Inbound ports | application/ports/inbound.py defines structural Python protocols for acquisition, verification and administration (dashboard, recovery, events, blocks and reports). The older register_log.py contract remains exclusive to V1. |
| RegisterLogUseCase and CloseBlockUseCase | SubmitSubmissionV2 and CloseBlockUseCase in application/use_cases/v2_acquisition.py share the acquisition transaction. |
| AnchorBlockUseCase | AnchorWorker continues to use AnchorStore and AnchorGateway. |
| VerifyIntegrityUseCase | RunAudit orchestrates the L1–L3 pipeline using EvidenceDigest, AuditStore, ChainReader and ReportStore. |
| ManageSystemUseCase | ManageSystemUseCase authorizes dashboard reads, recovery and filtered queries. It delegates event queries to ListEvents and block and report queries to ReportConsultationService. AdminAuthentication resolves the session. |
| Domain services | domain/evidence.py implements record protection, Merkle aggregation, block formation, chain and signature rules. domain/audit_evidence.py rebuilds evidence for read-only audits. |
| Key management | domain/keys.py defines the contract, re-exported by application/ports/key_management.py. The default factory injects KeyStoreAdapter into BlockEvidence. The adapter inherits the key operations from CryptographyKeys and retains the V2 interface for existing callers. The V3 verification adapter supplies only a public verification function. |
| Report consultation | application/use_cases/v3_reports.py consumes ReportStore and injected block and rate providers. adapters/exchange_rates.py handles HTTP, caching and fallback. |

The composition root in main.py, infrastructure/bootstrap.py and
infrastructure/v3_audit_wiring.py connects the adapters. PostgreSQL retains the atomic
eligibility checks and update for recovery. The in-memory development adapters remain
test doubles. No database migration or contract redeployment is required.

From backend/ with Python 3.12 and development dependencies installed, run
`python -m pytest -q tests/test_hexagonal_alignment.py tests/test_management_alignment.py`.
These eleven checks complement the release suite. Repeat the integrated release tests
before recording new totals or coverage in the report.
