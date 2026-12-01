# TrustLog Chain V2 — Contratto `TrustLogAnchor` e Gateway Sepolia

Documentazione operativa e verbale del branch `feature/blockchain` (Guida Operativa V2, pagine 10–11 e 14–16).

## 1. Specifiche del contratto

- **File sorgente**: `blockchain/contracts/TrustLogAnchor.sol`
- **ABI esportata**: `blockchain/contracts/TrustLogAnchor.abi.json` (allineata anche in `TRUSTLOG_ANCHOR_ABI` dentro `backend/app/adapters/blockchain/sepolia.py`)
- **Versione contratto (`CONTRACT_VERSION`)**: `2.0.0`
- **Compilatore**: Solidity `0.8.24` (via `solc` locale in `node_modules`, `optimizer=true`, `runs=200`, `evmVersion=shanghai`)
- **Rete di test esterna**: Ethereum Sepolia (`chain_id = 11155111`)
- **Politica di conferma V2**: `2` conferme (blocco di inclusione + 1 blocco successivo), con nuovo controllo del `blockHash` canonico della receipt e lettura coerente di `readHash(blockId)` e `lastAnchoredId()` dal contratto.
- **Regole on-chain**:
  - scrittura (`anchorBlock(uint256 blockId, bytes32 blockHash)`) riservata esclusivamente ad `authorizedWriter` (`UnauthorizedAccount`);
  - `blockId` sequenziali a partire da `1` (`NonSequentialBlockId`);
  - `blockHash` obbligatoriamente non-zero (`InvalidBlockHash`);
  - valori già ancorati immutabili e non sovrascrivibili (`BlockAlreadyAnchored`);
  - lettura pubblica (`lastAnchoredId()`, `readHash(uint256)`, `blockHashById(uint256)`) accessibile senza chiave privata.

## 2. Configurazione a runtime (senza segreti in Git)

| Variabile | Obbligatoria | Uso |
|---|---|---|
| `SEPOLIA_RPC_URL` oppure `SEPOLIA_RPC_URL_FILE` | Sì (deploy / live) | Endpoint JSON-RPC di Ethereum Sepolia (`chain_id = 11155111`) |
| `TRUSTLOG_CONTRACT_ADDRESS` | Sì (adapter / check) | Indirizzo del contratto `TrustLogAnchor` distribuito |
| `SEPOLIA_PRIVATE_KEY` oppure `SEPOLIA_PRIVATE_KEY_FILE` | Solo per scrittura (`prepare` / `deploy`) | Chiave privata del wallet dedicato autorizzato; **non richiesta** in sola lettura (`SepoliaAnchorGateway.from_env(read_only=True)`) |
| `TRUSTLOG_CHAIN_ID` | No (default `11155111`) | Chain ID atteso e verificato prima di preparare/inviare |
| `TRUSTLOG_REQUIRED_CONFIRMATIONS` | No (default `2`) | Numero minimo di conferme richieste per `status() == "confirmed"` |
| `TRUSTLOG_RUN_SEPOLIA_LIVE` | No (default disattivato) | Impostare a `1` per abilitare il test live volontario su Sepolia |

> Nota per `audit-log` / integrazione: l'adapter usa `web3==8.0.0` (testato su Python 3.12.16). Non modifica `backend/requirements.txt` (di competenza `feature/audit-log`).

## 3. Comandi nativi (senza Docker)

### Contratto Solidity (da `blockchain/`)

```bash
npm install
npm run compile         # compila TrustLogAnchor.sol ed esporta contracts/TrustLogAnchor.abi.json
npm test                # esegue i test su nodo Hardhat locale (blockchain/tests/TrustLogAnchor.test.js)
npm run deploy:local    # verifica lo script di deploy su rete locale Hardhat
```

### Deploy e verifica su Ethereum Sepolia (da `blockchain/`)

```bash
export SEPOLIA_RPC_URL="https://..."
export SEPOLIA_PRIVATE_KEY_FILE="/percorso/sicuro/sepolia_key.txt"

npm run check:sepolia
npm run deploy:sepolia
```

Lo script `deploy.js` verifica automaticamente `chain_id == 11155111`, saldo > 0, bytecode effettivamente presente on-chain, `CONTRACT_VERSION == "2.0.0"`, `authorizedWriter` e `lastAnchoredId == 0`, stampando in JSON indirizzo e `deploy_tx_hash`.

> Per i test isolati usare una distribuzione del contratto dedicata ai test; per la demo integrata usare una distribuzione separata coerente con i checkpoint del database.

### Verifica automatica unica (Windows PowerShell / Linux)

Per verificare in un solo comando kit condiviso, test V1/V2 offline del gateway e test Solidity Hardhat:

```bash
python blockchain/scripts/verify_blockchain_v2.py
```

Per includere anche la verifica **live in sola lettura su Ethereum Sepolia** del blocco `1` ancorato sul contratto di test (non richiede alcuna chiave privata):

```bash
python blockchain/scripts/verify_blockchain_v2.py --sepolia-readonly
```

### Test Python dell'adapter (da `backend/`, Python 3.12)

```bash
# Test offline (RPC simulato + contratto V1 + kit condiviso V2)
python -m pytest -ra tests/test_v2_gateway.py
python -m pytest -ra tests/test_v2_gateway.py tests/test_blockchain_gateway_contract.py tests/test_v2_shared_contract.py

# Prova live volontaria su Sepolia (richiede contratto già deployato e wallet finanziato)
export TRUSTLOG_RUN_SEPOLIA_LIVE=1
export SEPOLIA_RPC_URL="https://..."
export TRUSTLOG_CONTRACT_ADDRESS="0x..."
export SEPOLIA_PRIVATE_KEY_FILE="/percorso/sicuro/sepolia_key.txt"
python -m pytest -ra -s tests/test_v2_gateway.py -k test_live_sepolia_anchor_and_readback
```

## 4. ABI completa (`TrustLogAnchor` v2.0.0)

```json
[
  {
    "inputs": [],
    "stateMutability": "nonpayable",
    "type": "constructor"
  },
  {
    "inputs": [
      {
        "internalType": "uint256",
        "name": "blockId",
        "type": "uint256"
      }
    ],
    "name": "BlockAlreadyAnchored",
    "type": "error"
  },
  {
    "inputs": [],
    "name": "InvalidBlockHash",
    "type": "error"
  },
  {
    "inputs": [
      {
        "internalType": "uint256",
        "name": "expected",
        "type": "uint256"
      },
      {
        "internalType": "uint256",
        "name": "provided",
        "type": "uint256"
      }
    ],
    "name": "NonSequentialBlockId",
    "type": "error"
  },
  {
    "inputs": [
      {
        "internalType": "address",
        "name": "caller",
        "type": "address"
      }
    ],
    "name": "UnauthorizedAccount",
    "type": "error"
  },
  {
    "anonymous": false,
    "inputs": [
      {
        "indexed": true,
        "internalType": "uint256",
        "name": "blockId",
        "type": "uint256"
      },
      {
        "indexed": true,
        "internalType": "bytes32",
        "name": "blockHash",
        "type": "bytes32"
      },
      {
        "indexed": true,
        "internalType": "address",
        "name": "writer",
        "type": "address"
      }
    ],
    "name": "BlockAnchored",
    "type": "event"
  },
  {
    "inputs": [],
    "name": "CONTRACT_VERSION",
    "outputs": [
      {
        "internalType": "string",
        "name": "",
        "type": "string"
      }
    ],
    "stateMutability": "view",
    "type": "function"
  },
  {
    "inputs": [
      {
        "internalType": "uint256",
        "name": "blockId",
        "type": "uint256"
      },
      {
        "internalType": "bytes32",
        "name": "blockHash",
        "type": "bytes32"
      }
    ],
    "name": "anchorBlock",
    "outputs": [],
    "stateMutability": "nonpayable",
    "type": "function"
  },
  {
    "inputs": [],
    "name": "authorizedWriter",
    "outputs": [
      {
        "internalType": "address",
        "name": "",
        "type": "address"
      }
    ],
    "stateMutability": "view",
    "type": "function"
  },
  {
    "inputs": [
      {
        "internalType": "uint256",
        "name": "",
        "type": "uint256"
      }
    ],
    "name": "blockHashById",
    "outputs": [
      {
        "internalType": "bytes32",
        "name": "",
        "type": "bytes32"
      }
    ],
    "stateMutability": "view",
    "type": "function"
  },
  {
    "inputs": [],
    "name": "lastAnchoredId",
    "outputs": [
      {
        "internalType": "uint256",
        "name": "",
        "type": "uint256"
      }
    ],
    "stateMutability": "view",
    "type": "function"
  },
  {
    "inputs": [
      {
        "internalType": "uint256",
        "name": "blockId",
        "type": "uint256"
      }
    ],
    "name": "readHash",
    "outputs": [
      {
        "internalType": "bytes32",
        "name": "",
        "type": "bytes32"
      }
    ],
    "stateMutability": "view",
    "type": "function"
  }
]
```

## 5. Esiti verificati offline

Ambiente locale: Linux, Node.js `v22.23.1`, Hardhat `2.22.19`, `solc 0.8.24`, Python `3.12.16`, `pytest 9.2.0`, `web3 8.0.0`.

| Controllo | Comando | Esito |
|---|---|---|
| Kit condiviso V2 | `python -m unittest discover -s tests -p test_v2_shared_contract.py -v` | `3 passed` (`OK`) |
| Contratto Solidity (nodo locale) | `npm --prefix blockchain test` | `5 passing` (inizializzazione, sequenza + evento + lettura esterna, ID duplicato, account non autorizzato, ID non sequenziale e hash zero) |
| Deploy locale Hardhat | `npm --prefix blockchain run deploy:local` | OK (`chain_id=31337`, `contract_version=2.0.0`, `last_anchored_id=0`) |
| Adapter V2 offline (`sepolia.py`) | `python -m pytest -ra tests/test_v2_gateway.py` | `12 passed, 2 skipped` (skip volontario dei 2 test live Sepolia: read-only e scrittura) |
| Verifica unica automatica | `python blockchain/scripts/verify_blockchain_v2.py` | `ALL CHECKS PASSED` (3 kit + 17 pytest V1/V2 + 5 Hardhat Solidity) |
| Verifica live read-only Sepolia (senza chiave privata) | `python blockchain/scripts/verify_blockchain_v2.py --sepolia-readonly` | `1 passed` (verifica `chain_id=11155111`, bytecode, `last_anchored_id>=1`, `read_hash(1)` e `status(tx)=="confirmed"`) |
| Regressione V1 + V2 (senza DB PG) | `python -m pytest -ra tests/test_v2_gateway.py tests/test_blockchain_gateway_contract.py tests/test_v2_shared_contract.py tests/test_evidence_format.py tests/test_register_log.py tests/test_acquisition_api.py tests/test_bootstrap.py` | `138 passed, 1 skipped` |

## 6. Prova live su Ethereum Sepolia

- **Stato attuale**: `SUPERATA` (`2026-12-01`) — distribuzione dedicata ai test su Ethereum Sepolia, ancoraggio del blocco `1` con `0x11` × 32, verifica di 2 conferme, controllo del `blockHash` della receipt e rilettura on-chain verificata anche in modalità `read_only=True` (senza chiave privata).
- **Comando eseguito (da `backend/`)**:
  ```bash
  TRUSTLOG_RUN_SEPOLIA_LIVE=1 \
  SEPOLIA_RPC_URL_FILE=../secrets/sepolia_rpc.txt \
  TRUSTLOG_CONTRACT_ADDRESS=0xf5b1E260B4ea3A9702f2AcE908f6666035a28038 \
  SEPOLIA_PRIVATE_KEY_FILE=../secrets/sepolia_key.txt \
  python -m pytest -ra -s tests/test_v2_gateway.py -k test_live_sepolia_anchor_and_readback
  ```
- **Esito**: `1 passed, 12 deselected in 34.43s`.

| Campo | Valore osservato su Ethereum Sepolia |
|---|---|
| Rete / Chain ID | `Ethereum Sepolia / 11155111` |
| Versione contratto | `2.0.0` |
| Indirizzo contratto (test) | `0xf5b1E260B4ea3A9702f2AcE908f6666035a28038` |
| Account autorizzato (`authorizedWriter`) | `0x8AFFE73bEC818b720f023A4c1f450F431C35087e` |
| Tx di deploy | `0x7c9618ab24874511cf5ab2d18231243d936e71caad020a522cc3f717d8ee2a31` (blocco `12251573`) |
| `block_id` | `1` |
| `block_hash` atteso | `0x1111111111111111111111111111111111111111111111111111111111111111` |
| `tx_hash` ancoraggio | `0x741cb6ceacfe0df6943fc5ba4082c508668c0e510a4384f73e678625f110121d` |
| Altezza blocco / conferme | Blocco inclusione `12251579`, verificato al blocco `12251580` (`2` conferme) |
| Valore riletto (`read_hash(1)`) | `0x1111111111111111111111111111111111111111111111111111111111111111` |
| `last_anchored_id()` | `1` |
| Link Etherscan (contratto) | https://sepolia.etherscan.io/address/0xf5b1E260B4ea3A9702f2AcE908f6666035a28038 |
| Link Etherscan (tx deploy) | https://sepolia.etherscan.io/tx/0x7c9618ab24874511cf5ab2d18231243d936e71caad020a522cc3f717d8ee2a31 |
| Link Etherscan (tx blocco 1) | https://sepolia.etherscan.io/tx/0x741cb6ceacfe0df6943fc5ba4082c508668c0e510a4384f73e678625f110121d |

> Nota per la demo integrata V2: per la demo con il database reale distribuire un'istanza separata del contratto (`npm run deploy:sepolia`) così `lastAnchoredId` riparte da `0` in modo coerente con i blocchi creati dal backend.
