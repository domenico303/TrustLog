# TrustLog Security V3

Base di sviluppo `fd4a736`. Dal bootstrap il coordinatore può importare
`app.adapters.cryptography.v3_evidence.build_evidence_digest` e chiamarla senza argomenti.
Impostare `TRUSTLOG_TRUSTED_PUBLIC_KEY_FILE` al file distribuito dal coordinatore
(default `/run/secrets/trusted_public_key`), contenente 32 byte Ed25519 oppure 64 cifre esadecimali.
La chiave fidata proviene dall'esterno del database. I test usano la chiave sintetica
e le copie in memoria dei vettori di `backend/tests/fixtures/v2_evidence_vectors.json`.

| Caso | Esito osservabile |
|---|---|
| Blocchi V2 con 1, 2 e 3 eventi | L1 e L2 validi, stesso hash byte per byte, inclusa la foglia dispari |
| Ciphertext alterato | L1 restituisce digest_mismatch e posizione |
| Ciphertext e digest riscritti | L1 valido, L2 segnala radice, hash e firma |
| Riscrittura anche di radice e hash | L2 segnala invalid_signature |
| Firma assente o falsa | missing_signature o invalid_signature. Nel test del worker la pubblicazione si ferma prima della preparazione, con zero broadcast |
| Predecessore diverso | previous_hash |
| Ultimo evento rimosso | event_count e divergenza della ricostruzione |
| Ordine invertito | record_order con posizione |
| Solo hash dichiarato alterato | header_hash, rebuilt_hash restituisce l'hash dei dati conservati |

Il chiamante associa ogni Issue all'ID del blocco. L'audit ricalcola il digest dei record,
la radice in ordine, il numero di eventi e l'hash dell'header con le primitive V2.
I test impediscono l'uso di decrypt, open_event e sign durante l'audit.
La consultazione in chiaro richiede una sessione amministrativa attiva nel caso d'uso ConsultEvent.
Un blocco mai ancorato ed eliminato integralmente può non lasciare evidenze locali.
La prova QAS-6 con sentinella nelle tabelle PostgreSQL spetta all'integrazione con Database.

## Login e integrazione della shell

Importare createSession da login/session.mjs e creare una sola istanza con un callback
expired che cancella i dati della vista e torna al login. Prima di mostrare dashboard,
verify o reports, attendere session.current(). Un risultato null richiede il login.
In caso di errore di rete rimuovere i dati riservati e mostrare lo stato di errore.
Iniettare session nel contesto passato a login(view, ctx). Collegare il pulsante Esci
con logout(button, session, showError) da login/page.mjs. Per le API usare
session.api(path, {method, body}), che invia il token CSRF nelle mutazioni e
segnala il 401 al callback. Controllare anche il ritorno alla scheda e la scadenza
con la pagina aperta. login/preview.mjs contiene un esempio completo.

Il server V2 valida le credenziali, i cookie, la scadenza e il CSRF. Il login usa
il token del modulo V2. La shell statica originale conserva la modalità dimostrativa.
Il collegamento della shell di release al servizio di sessione e l'HTTPS sono a cura di Domenico.

## Riproduzione

Dalla cartella backend con Python 3.12:

    python -m pip install -r requirements-security-v3.txt
    python -m pytest -q tests/test_v2_evidence.py tests/test_v3_evidence.py tests/test_v3_security_session.py tests/test_v2_api.py
    python -m app.infrastructure.v3_security_preview

Aprire http://127.0.0.1:8767/security-preview/ e accedere con demo-admin e trustlog-demo.
Le credenziali e i dati in memoria sono esclusivi della preview locale. Le rotte di sessione
sono quelle del backend V2. Per ripetere la verifica automatica in un secondo terminale
con lo stesso interprete, dalla cartella backend:

    python -m pip install playwright
    python -m playwright install chromium
    python tests/v3_security_browser.py

Conservare il riepilogo di pytest e l'hash dopo il commit.
