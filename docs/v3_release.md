# TrustLog V3 - Verbale di rilascio

## Collaudo della console e lettura Sepolia - 10f4ed7

| Prova | Risultato osservato |
|---|---|
| Suite backend offline | 386 test superati, 3 test live saltati. Modifiche collaudate sulla base 06b0f99 e poi salvate nel commit 10f4ed7. |
| Console con Chromium e PostgreSQL | Sei rotte amministrative verificate. Login, dashboard, selezione di due eventi, verifica locale L1/L2 e apertura del report riusciti. Lo stesso report_id risultava leggibile dopo il riavvio del backend. Verificati anche accesso anonimo, CSRF e logout. Gateway di ancoraggio simulato. |
| Lettore V3 su Ethereum Sepolia | Test live in sola lettura eseguito separatamente su 10f4ed7. Un test superato in 3,56 s. Hash del blocco TrustLog 1 uguale al riferimento della demo V2. |

### Riferimento della lettura live

- Test: `tests/test_v3_chain_reader.py::test_live_v3_reader_on_demo_contract`
- Rete: Ethereum Sepolia, chain ID `11155111`
- Contratto demo: `0x320b9aF38c66a9c10C103d11Df464964150cBe15`
- Altezza Ethereum: `12277351`
- Hash del blocco Ethereum: `0xc2ee038052b38542f7f4a2da242c3db59b1ecbec9ce7a96ce9bed4f5b1e1099a`
- Ultimo ID TrustLog ancorato nella vista: `1`
- Hash del blocco TrustLog 1 letto dal contratto: `0xa7f77a19746b6e9240b26b62c2b37a9cc962e4e2ed8e89401c54a099928427f0`

## QAS-9 - Misura b5ac174e277e

Commit misurato: 10f4ed7f33669036ebac4aa70e6b083ba60da6d1.

- Profilo nominale: 1.000 eventi con payload JSON da 2.048 byte ciascuno. Corpo HTTP di 2171952 byte a fronte del limite di 1048576 byte. Esito: HTTP 413. Nessun tempo di commit per questo profilo.
- Profilo adattato: 100 invii distinti da 400 eventi, con payload JSON da 2.048 byte per evento. p95: **0.107301 s**. Soglia preliminare di 2 s **rispettata sul profilo adattato**.
- Metodo: 95° valore su 100 tempi ordinati, senza campioni di riscaldamento. Misura da ingresso ASGI a ritorno del caso di acquisizione dopo il commit PostgreSQL. Conferma del gateway simulato prima del successivo invio, fuori dal tempo misurato.
- Ambiente: Python 3.12.16, PostgreSQL 16.15 (Debian 16.15-1.pgdg13+2). Limiti Docker per ciascuno dei due container: 1 vCPU e 2 GiB.
- Evidenze: [campioni CSV](qas9/b5ac174e277e/samples.csv) e [riepilogo JSON](qas9/b5ac174e277e/result.json).

## Matrice automatica del candidato V3

| QAS | Prova | Riscontro |
|---|---|---|
| 1 | Digest del record alterato | `test_rewrite`, `test_l1_only_on_selected_records` |
| 2 | Riscrittura con digest ricalcolato | `test_record_rewritten_with_updated_digest_is_caught_by_l2` |
| 3A | Difformita tra prove locali e ancoraggio | `test_recomputed_digest_caught_by_l2_and_l3` |
| 3B | Blocco intermedio o finale assente, rete interrotta | `test_last_of_three_deleted_is_detected`, `test_middle_deletion_full_scope_uses_onchain_predecessor`, `test_rpc_interrupted_halfway_keeps_proven_anomaly` |
| 4 | Firma assente e zero pubblicazioni | `test_qas4_failed_block_without_signature_flagged_zero_publications` |
| 5 | Cinque tentativi e gate chiuso | `test_qas5_five_attempts_30s_gate_closed_no_new_registration` |
| 6 | Payload sentinella cifrato nello store | `test_encrypted_payload_survives_storage_without_cleartext` |
| 7 | Replay, collisione e gate chiuso | `test_identical_replay_200_without_writes_even_with_gate_closed`, `test_same_key_different_content_409`, `test_new_submission_with_gate_closed_503_retry_after` |
| 8 | Cicli esclusivi da due processi e acquisizione sospesa | `test_second_process_excluded_during_reserved_audit`, `test_audit_excludes_new_submissions_and_publications` |
| 9 | Latenza ASGI fino al commit | p95 0.107301 s, 100 invii da 400 eventi. Profilo da 1000 eventi: HTTP 413. |
| 10 | Riconciliazione dopo arresto o risposta persa | `test_restart_after_prepare_reuses_signed_bytes_without_second_nonce`, `test_lost_receipt_after_broadcast_reconciles_same_tx`, `test_delayed_and_duplicated_rpc_responses_produce_at_most_one_valid_anchor` |
| 11 | Contratto gateway e sostituzione nel collaudo browser | `test_publish_confirm_and_read_block_hash`, `test_failed_transaction_does_not_advance_counter` |
| 12 | Rapporto parziale con esito esplicito | `test_partial_report_still_200`, `test_rpc_unavailable_keeps_l1_l2` |
| 13 | Provenienza e account amministrativo distinti | `test_qas13_declared_fields_and_trustlog_account_are_distinct` |

Backend: 387 test superati. Test live saltati: test_live_sepolia_readonly_verify_anchored_block, test_live_sepolia_anchor_and_readback, test_live_v3_reader_on_demo_contract.

Chromium su HTTPS locale: cookie Secure e HttpOnly, POST protetta da CSRF, recupero dello stesso blocco fallito, conferma e riapertura delle acquisizioni. PostgreSQL 16 isolato e gateway simulato.

Riproduzione dalla radice: `py -3.12 scripts/verify_release_v3.py`. Il JUnit di ciascuna esecuzione viene salvato nella directory Git locale. Per la lettura reale su Sepolia vedere il verbale della prova live.
