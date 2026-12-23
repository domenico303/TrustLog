#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
if ! bash scripts/start_desktop_linux.sh simulated; then
    message="Avvio TrustLog fallito. Consulta il messaggio nel terminale di avvio."
    if command -v zenity >/dev/null; then zenity --error --text="$message"; fi
    if [[ -t 0 ]]; then read -rp "Premi Invio per chiudere"; fi
    exit 1
fi
