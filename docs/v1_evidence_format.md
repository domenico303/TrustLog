# TrustLog Chain — formato delle evidenze di prova V1

Per riprodurre i byte della fixture, serializzare il valore JSON in UTF-8 senza
BOM né fine riga. Ordinare le chiavi degli oggetti a ogni livello per punto di
codice Unicode crescente. Mantenere l'ordine degli elementi degli array.
Usare la virgola e i due punti senza spazi aggiunti. Conservare gli spazi
interni alle stringhe. Scrivere direttamente i caratteri Unicode, mantenendo
gli escape richiesti da JSON. Usare solo numeri JSON finiti.

Prima della serializzazione, esprimere i campi timestamp in UTC con il suffisso
`Z`. Gli istanti della fixture hanno precisione al secondo, ad esempio
`2026-11-30T10:00:00+01:00` diventa `2026-11-30T09:00:00Z`.
La serializzazione JSON conserva le stringhe ricevute: la conversione in UTC
dei campi temporali avviene a monte.

## Vettore di riferimento

Il valore in ingresso è il solo payload del primo evento della fixture di pagina 7:

- Input: `{"action": "login"}`
- Testo canonico: `{"action":"login"}`
- Byte UTF-8 in esadecimale: `7b22616374696f6e223a226c6f67696e227d`

Da `backend/` eseguire `python -m pytest tests/test_evidence_format.py`.
Il vettore verifica la serializzazione. In V2 il digest individuale viene
calcolato sul record cifrato. Ai confini con il gateway blockchain l'hash di
blocco è passato come 32 byte grezzi.
