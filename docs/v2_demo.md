# TrustLog V2 — Demo di ancoraggio su Ethereum Sepolia

La sorgente `pam-demo` ha inviato i due eventi di `v2-001` a `POST /api/v2/submissions`.
Il backend ha risposto `HTTP 201` con `block_id = 1`, `event_count = 2` e `anchor_status = pending`.
Dopo la pubblicazione su Sepolia, PostgreSQL ha registrato lo stato `confirmed`.

## Verifica end-to-end

Il `block_hash` letto da `public.v2_blocks` per `pam-demo/v2-001` coincide con
il valore restituito da `readHash(1)` sul contratto della demo.

Hash verificato: `a7f77a19746b6e9240b26b62c2b37a9cc962e4e2ed8e89401c54a099928427f0`

- [Transazione di ancoraggio del blocco 1](https://sepolia.etherscan.io/tx/0x918fed492a08dea51408a2b0e6a25782fec20a02c40795aee4252126d5506d8f)
- [Contratto TrustLogAnchor della demo](https://sepolia.etherscan.io/address/0x320b9aF38c66a9c10C103d11Df464964150cBe15)
- [Transazione di deploy](https://sepolia.etherscan.io/tx/0x597017e843b45dabcaf0da1cb1387276c1444620b873a0cb939695f51f07b1aa)
