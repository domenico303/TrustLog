# TrustLog V2 - Verifica del branch database

- Responsabile: Domenico
- Branch: `feature/database`
- Commit del codice verificato: `14be765`
- Suite completa del branch: **134 test superati, 0 saltati**
- Ambiente: Python 3.12 in Docker, PostgreSQL 16, database `trustlog_test`

## Migrazioni

- Su database vuoto, il runner ha applicato 001 e 002. Alla seconda
  esecuzione ha riconosciuto la migrazione 002 gia registrata.
- Su database V1 popolato, dopo la migrazione 002 sono stati riletti
  l'intestazione e tutti i campi dei due eventi originali, in ordine e1, e2.

## Persistenza V2

- Account e sessioni: verificati login normalizzato, scadenza e revoca.
- Blocchi: verificata la rilettura dei dati cifrati nell'ordine originale.
- Atomicita: il rifiuto del secondo evento ha annullato l'intero invio.
  Il tentativo successivo ha potuto riutilizzare lo stesso ID.
- Concorrenza: la seconda acquisizione ha atteso il commit della prima
  e ha riletto la stessa ricevuta. Conteggi finali: 1 blocco, 1 evento,
  1 ancoraggio.
- Ancoraggi: verificati lease esclusivo, recupero dei byte firmati,
  registrazione del broadcast, conferma, retry e sospensione.
  Al quinto insuccesso il lavoro e passato a failed e il gate e rimasto chiuso.

La verifica end-to-end della V2, inclusa la transazione reale su Sepolia,
si svolge sul branch di integrazione.
