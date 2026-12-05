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
