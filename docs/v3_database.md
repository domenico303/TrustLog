# TrustLog V3 - Database

## Migrazione e upgrade a V3

Dalla radice del repository, con Docker attivo, eseguire in PowerShell:

    docker compose up -d --wait db
    py -3.12 .\scripts\migrate_v3.py --database trustlog_test

Il database di destinazione deve già esistere. Il runner V2 prepara le
tabelle V1 se assenti e verifica la migrazione 002. Il runner V3 applica
poi 003_audit.sql e 004_reports.sql in una transazione. La 003 aggiunge
la prenotazione di audit allo stato della catena. La 004 crea le tabelle
dei report e delle associazioni agli ID di blocco. Un report resta
ricercabile anche tramite un blocco mancante dal registro locale.

La tabella schema_migrations registra versione, checksum e istante di
applicazione. Un checksum diverso da quello registrato interrompe il runner.

### Collaudo del runner

Commit del runner: f5c5a4c. Ambiente: Windows PowerShell, Docker
Compose e PostgreSQL 16. Database di prova: trustlog_test.

| Scenario | Risultato osservato |
|---|---|
| Upgrade da V2 popolata | Prima dell'upgrade erano presenti un invio V1 con due eventi e un blocco V2 con due eventi e un ancoraggio pending. Dopo l'upgrade, conteggi e impronte delle cinque tabelle coincidevano con la baseline. Lo storico riportava 002, 003 e 004. |
| Seconda esecuzione | Conteggi e impronte delle cinque tabelle invariati. Versioni, checksum e istanti di applicazione delle migrazioni identici a quelli precedenti alla seconda esecuzione. |
| Avvio da database vuoto | Il database isolato partiva con zero tabelle in public. Dopo il runner erano presenti le 11 tabelle attese, il gate era aperto, last_block_id era nullo e nessuna prenotazione di audit era attiva. Il progetto Compose temporaneo è stato rimosso. |

L'invio V1 di prova era upgrade-test/v1-before-v3, con eventi e1 ed e2.
Il blocco V2 era upgrade-test/v2-before-v3, ID 1, con ricevuta pending.
Il confronto prima e dopo l'upgrade ha verificato la conservazione dei
byte di digest e firma sintetici.

## Coordinamento dei cicli

La riga singleton serializza prenotazione, acquisizione, avvio del worker e
richiesta di recupero. Il worker usa SKIP LOCKED e riprova al ciclo successivo.
request_recovery(block_id) riaccoda solo la testa failed e conserva la transazione
preparata per la riconciliazione. La conferma riapre il gate. Durante la diagnostica
il recupero solleva CycleBusy. Il chiamante deve autorizzare il recupero prima di
invocare questo metodo e tradurre il conflitto di ciclo nella risposta appropriata.

build_audit_store(pool) fornisce lo snapshot e list_blocks filtra per sorgente e
intervallo inclusivo. Il rinnovo usa una connessione indipendente e confronta token
e scadenza con l'orologio PostgreSQL. Il pool va dimensionato considerando anche
questa connessione. In caso di perdita del lease il chiamante deve attendere
l'uscita riuscita dal contesto prima di salvare un rapporto completo. Un processo
terminato smette di rinnovare; una nuova prenotazione puo subentrare alla scadenza.
