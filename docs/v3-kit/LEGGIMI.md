# TrustLog V3 · Kit console
Base applicativa: main al commit 8abee24. Estrazione e primo commit a cura di Domenico. I quattro branch UI derivano dallo stesso commit del kit.

## Avvio rapido
Dalla radice estratta: `py -3.12 -m http.server 8765 --bind 127.0.0.1 --directory backend/app/static/v3`. Aprire http://127.0.0.1:8765/ . Credenziali demo: demo-admin / trustlog-demo. Per chiudere Ctrl+C. Usare localhost per i moduli ES e crypto.randomUUID.

## Percorso di prova
1. Login. Il blocco 2 fallito mostra motivo e acquisizioni sospese. Cambiare lo scenario in Operativo.
2. Dashboard → Verifica questi log → selezionare e1 → Locale. Il rapporto riporta L3 non richiesto.
3. Copiare l'URL del rapporto e aggiornare la stessa scheda. Restano ID e risultato.
4. Scenario Ultimo blocco assente → Verifica → Completa: blocco 2 presente solo nella catena simulata; anomalia L3.
5. Scenario RPC indisponibile → verifica completa: L3 inconclusivo. In stato In attesa il comando di audit rimane sospeso.
6. Esci e apri il precedente link: compare il login. Lo storico dimostrativo dura per la scheda.

## Cosa contiene
backend/app/application/ports/v3.py e test_v3_shared_contract.py sono le aggiunte Python al codice V2 (Python 3.12). I moduli statici e i dati in shared/fixtures.json permettono lo sviluppo parallelo senza servizi esterni.
Test del kit da root: `node --test docs/v3-kit/contract-tests.mjs` (Node 22+). Dal backend del progetto V2: `py -3.12 -m unittest discover -s tests -p test_v3_shared_contract.py`.

## Confine di rilascio
La preview è esclusivamente locale. Usa dati sintetici, sessionStorage e una password visibile per provare le schermate. Nel prodotto si usano sessioni V2, autorizzazioni server, report persistiti in PostgreSQL, HTTPS e secret V2. Non pubblicare il server statico demo come console di produzione. Il selettore scenario e shared/model.mjs restano dedicati ai test. Un errore del backend reale deve emergere nell'interfaccia; nessun fallback automatico a fixture.

## Prova browser opzionale
Con la preview in esecuzione, in un secondo terminale: `py -3.12 -m pip install playwright`, `py -3.12 -m playwright install chromium`, quindi `py -3.12 docs/v3-kit/browser_smoke.py`. Atteso: OK al termine di login, navigazione, verifica, rilettura report e logout.
