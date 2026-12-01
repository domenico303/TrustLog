# TrustLog — formato delle evidenze V2

## Integrazione

Da app.adapters.cryptography.v2 importare KeyStoreAdapter. Il costruttore
KeyStoreAdapter(aes_key, signing_seed, trusted_public_key) riceve tre valori bytes
da 32 byte. Il bootstrap legge i secret da file esterni al repository e al DB
e decodifica l'eventuale rappresentazione hex prima di iniettarli.
La chiave AES-256, il seed privato Ed25519 e le credenziali Ethereum sono distinti.
Il verificatore usa la chiave pubblica Ed25519 configurata come fidata.
L'adapter offre i quattro metodi KeyManagementPort V1 e i cinque metodi
EvidenceService del kit. La dipendenza Python aggiuntiva è cryptography
(verificata con 50.0.0). Per il worker, pubblicare solo se entrambi i risultati
verify_l1(bundle.records).ok e verify_l2(bundle, expected_prev_hash).ok sono veri.
Passare l'hash del blocco precedente recuperato dallo store, oppure 32 byte zero
per il blocco 1. Il gateway riceve block_hash come 32 byte grezzi.

## Serializzazione ed evento

Usare JSON in UTF-8 senza BOM, spazi aggiunti o fine riga. Ordinare tutte le
chiavi per punto di codice Unicode e conservare l'ordine degli array. Usare
i caratteri Unicode direttamente e gli escape obbligatori JSON. Sui numeri
si usa json.dumps di Python 3.12 con allow_nan=False. I timestamp arrivano
come datetime con fuso, sono convertiti in UTC e scritti sempre con sei cifre
per i microsecondi e suffisso Z. I valori binari nei JSON sono hex minuscolo.

seal cifra solo il payload canonico. Il contesto AAD è un oggetto con version=2,
source_id, submission_id, position (da zero), event_id, timestamp, admin_id,
action_type e metadata. AES-256-GCM usa nonce casuali di 12 byte da CSPRNG
e tag di 16 byte. La generazione casuale offre unicità probabilistica per chiave.
Separare le chiavi per ambiente e gestire il budget d'uso per chiave al deployment.
Il digest è SHA-256 del JSON canonico con aad come oggetto e nonce, ciphertext,
tag come stringhe hex. open_event autentica, controlla il digest e restituisce
EventV2. Una decifratura rifiutata solleva DecryptionError.

## Struttura del blocco

close_block ordina per position e richiede una sequenza completa da 0, un solo
invio e record validi. La foglia è SHA-256(0x00 || digest). Ogni nodo interno è
SHA-256(0x01 || sinistro || destro), concatenando byte grezzi. Una singola foglia
è già la radice. A ogni livello dispari con più di un nodo si duplica l'ultimo.
L'header contiene version=2, block_id, source_id, submission_id, merkle_root,
event_count, closed_at e prev_hash. L'hash è SHA-256 del JSON canonico dell'header.
Ed25519 firma quei 32 byte. La verifica controlla i record nell'ordine ricevuto.

| Modifica | Esito previsto |
|---|---|
| Solo digest alterato | L1 digest_mismatch alla posizione interessata |
| Ciphertext, AAD o tag alterato | L1 digest_mismatch e gcm_authentication |
| Ciphertext e digest ricalcolato | L1 gcm_authentication e L2 merkle_root |
| Ordine scambiato | L2 record_order e, con foglie distinte, merkle_root |
| Evento mancante | L2 event_count |
| Firma assente o errata, oppure chiave fidata diversa | L2 missing_signature oppure invalid_signature |
| Predecessore diverso dal valore atteso | L2 previous_hash |
| Header modificato senza aggiornare block_hash | L2 header_hash |

## Vettori e riproduzione

tests/fixtures/v2_evidence_vectors.json contiene chiavi e nonce **solo per i test**,
payload canonico, AAD, ciphertext, tag, digest e tre header con radice, hash e
firma. I primi due eventi derivano dal kit comune. Il terzo aggiunge un fuso
+01:00, microsecondi, un array e caratteri accentati. I tre blocchi vettoriali
sono esempi indipendenti del blocco 1. I risultati attesi sono prodotti
separatamente con Node.js crypto e confrontati con l'adapter Python.
La suite verifica anche il collegamento tra due blocchi consecutivi.

Da backend/, con Python 3.12, eseguire:

    python -m pytest -ra tests/test_v2_evidence.py
    python -m pytest -ra tests/test_v2_shared_contract.py
