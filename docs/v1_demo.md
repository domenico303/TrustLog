
## Verifica V1 del branch `feature/security`

- Commit verificato: `023aed6`
- Ambiente: Windows, Python 3.12.10, pytest 9.2.0
- Test eseguito da `backend/`: `python -m pytest tests/test_evidence_format.py`
- Esito: `2 passed`

## Prova di integrazione V1

Branch: `integration/v1`. Stack avviato con Docker Compose. La pagina `/docs` ha risposto con HTTP 200.

| Prova | Esito osservato |
|---|---|
| Invio valido | `POST /test/submissions` ha restituito HTTP 201. La ricevuta contiene `source_id=pam-demo`, `submission_id=invio-001` ed `event_count=2`. |
| Ordine degli eventi | La query con `ORDER BY position` ha restituito `(0, e1)` e `(1, e2)`. |
| Invio incompleto | Per `invio-002`, senza timestamp del secondo evento, l'API ha restituito HTTP 422. In PostgreSQL risultano 0 invii e 0 eventi per quella chiave. |
| Invio duplicato | Ripetendo `invio-001`, l'API ha restituito HTTP 409. In PostgreSQL rimangono 1 invio e 2 eventi per quella chiave. |

### Test automatici sulla versione integrata

- Rollback su `trustlog_test`: `test_second_event_failure_rolls_back_entire_submission` superato (`1 passed in 0.30s`). Il fallimento sul secondo evento ha annullato l'intero invio.
- Contratti security e blockchain: `test_evidence_format.py` e `test_blockchain_gateway_contract.py` eseguiti insieme (`7 passed`).
- Suite completa su `integration/v1`: `124 passed, 1 warning in 1.12s`.
