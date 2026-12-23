#!/usr/bin/env bash
set -euo pipefail

ADMIN_USER="demo-admin"
ADMIN_PASS="DemoAdmin2026!"
USE_SEPOLIA=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --sepolia)
      USE_SEPOLIA=1
      shift
      ;;
    --admin-user)
      ADMIN_USER="$2"
      shift 2
      ;;
    --admin-pass)
      ADMIN_PASS="$2"
      shift 2
      ;;
    -h|--help)
      echo "Usage: ./scripts/start_demo.sh [--sepolia] [--admin-user USER] [--admin-pass PASS]"
      echo "  Default: PostgreSQL 16 + real crypto + simulated blockchain gateway (no Sepolia secrets needed)."
      echo "  --sepolia: uses compose.sepolia.yaml (requires secrets/sepolia_private_key.txt)."
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# Use the container-only, seeded entry point for Docker Compose on Linux.
if [[ "$(uname -s)" == Linux ]] && docker compose version >/dev/null 2>&1 && ! docker --version | grep -qi podman; then
  mode=simulated
  if [[ "$USE_SEPOLIA" -eq 1 ]]; then mode=sepolia; fi
  export TRUSTLOG_DEMO_ADMIN_USER="$ADMIN_USER" TRUSTLOG_DEMO_ADMIN_PASS="$ADMIN_PASS"
  exec bash scripts/start_desktop_linux.sh "$mode"
fi

if [[ -x "backend/.venv/bin/python" ]]; then
  PY="backend/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="python3"
else
  echo "ERROR: python3 non trovato." >&2
  exit 1
fi

if command -v docker >/dev/null 2>&1; then
  COMPOSE=(docker compose)
elif command -v podman-compose >/dev/null 2>&1; then
  COMPOSE=(podman-compose)
else
  echo "ERROR: ne 'docker' ne 'podman-compose' trovati." >&2
  exit 1
fi

if [[ "$USE_SEPOLIA" -eq 1 ]]; then
  OVERLAY="compose.sepolia.yaml"
  MODE_LABEL="Sepolia live (compose.yaml + compose.sepolia.yaml)"
  if [[ ! -s "secrets/sepolia_private_key.txt" ]]; then
    echo "ERROR: manca secrets/sepolia_private_key.txt (necessario per --sepolia)." >&2
    echo "Suggerimento: esegui senza --sepolia per la demo standard con gateway simulato." >&2
    exit 1
  fi
else
  OVERLAY="compose.simulated.yaml"
  MODE_LABEL="Demo standard con gateway simulato (compose.yaml + compose.simulated.yaml)"
fi

COMPOSE_FILES=(-f compose.yaml -f "$OVERLAY")
DOCKER_VER="$(docker --version 2>&1 || true)"
if [[ "$DOCKER_VER" == *[Pp]odman* ]] || [[ "${COMPOSE[0]}" == "podman-compose" ]]; then
  COMPOSE_FILES+=(-f compose.podman.yaml)
fi

echo "[1/5] Verifica/generazione segreti base non esistenti..."
"$PY" scripts/init_demo_secrets.py

echo "[2/5] Avvio servizi container ($MODE_LABEL)..."
"${COMPOSE[@]}" "${COMPOSE_FILES[@]}" up -d --build

echo "[3/5] Attesa stato pronto del database..."
DB_READY=0
for _ in $(seq 1 30); do
  if "${COMPOSE[@]}" "${COMPOSE_FILES[@]}" exec -T db pg_isready -h 127.0.0.1 -U trustlog >/dev/null 2>&1; then
    DB_READY=1
    break
  fi
  sleep 2
done
if [[ "$DB_READY" -ne 1 ]]; then
  echo "ERROR: il servizio db non e diventato pronto nei tempi previsti." >&2
  exit 1
fi

echo "[4/5] Applicazione migrazioni V3 e verifica account admin..."
"$PY" scripts/migrate_v3.py --database trustlog

set +e
ADMIN_OUT="$(printf '%s\n' "$ADMIN_PASS" | "${COMPOSE[@]}" "${COMPOSE_FILES[@]}" exec -T backend \
  python -m app.infrastructure.create_admin --login "$ADMIN_USER" --password-stdin 2>&1)"
ADMIN_RC=$?
set -e

if [[ -n "$ADMIN_OUT" ]]; then
  echo "$ADMIN_OUT"
fi
if [[ "$ADMIN_RC" -ne 0 ]] && ! echo "$ADMIN_OUT" | grep -Eqi "already exists|duplicate|unique|IntegrityError|UniqueViolation"; then
  echo "ERROR: creazione/verifica account admin fallita (exit code $ADMIN_RC)." >&2
  exit 1
fi

echo "[5/5] Verifica endpoint web /console/..."
OK_HTTP=0
for _ in $(seq 1 15); do
  STATUS="$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/console/ || true)"
  if [[ "$STATUS" == "200" ]]; then
    OK_HTTP=1
    break
  fi
  sleep 2
done

if [[ "$OK_HTTP" -eq 1 ]]; then
  echo "ESITO ATTESO: OK - Ambiente pronto su http://127.0.0.1:8000/console/ (utente: $ADMIN_USER)."
  exit 0
else
  echo "ESITO ATTESO: FALLITO - /console/ non ha risposto con HTTP 200." >&2
  exit 1
fi
