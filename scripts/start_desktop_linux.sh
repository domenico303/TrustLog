#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:?modalita richiesta}
case "$mode" in
 simulated) export TRUSTLOG_HTTP_PORT=8000 ;;
 sepolia) export TRUSTLOG_HTTP_PORT=8001
    [[ -s secrets/sepolia_private_key.txt ]] || { echo "Prepara secrets/sepolia_private_key.txt come indicato nel README."; exit 1; } ;;
 *) exit 2 ;;
esac
project="trustlog-linux-$mode"
export COMPOSE_PROJECT_NAME="$project"
export TRUSTLOG_SECRETS_DIR="./secrets/$project"
mkdir -p "$TRUSTLOG_SECRETS_DIR"

IS_PODMAN=0
DOCKER_VER="$(docker --version 2>&1 || true)"
if [[ "$DOCKER_VER" == *[Pp]odman* ]]; then
  IS_PODMAN=1
fi

NEED_SELINUX_BYPASS=$IS_PODMAN
if command -v getenforce >/dev/null 2>&1 && [[ "$(getenforce 2>/dev/null || true)" == "Enforcing" ]]; then
  NEED_SELINUX_BYPASS=1
fi

c=(docker compose -p "$project" -f compose.yaml -f "compose.$mode.yaml" -f compose.desktop.yaml)
if [[ $mode == simulated ]]; then c+=(-f compose.simulated-state.yaml); fi
if [[ $NEED_SELINUX_BYPASS -eq 1 ]]; then c+=(-f compose.podman.yaml -f compose.podman-desktop.yaml); fi

"${c[@]}" build prepare
if [[ "$mode" == "simulated" ]]; then
    echo "Ripristino ambiente simulato: eliminazione dei volumi precedenti..."
    "${c[@]}" down -v
fi
"${c[@]}" run --rm --no-deps -T prepare

if [[ $IS_PODMAN -eq 1 ]]; then
  "${c[@]}" up -d db
  DB_READY=0
  for _ in $(seq 1 30); do
    if "${c[@]}" exec -T db pg_isready -h 127.0.0.1 -U trustlog >/dev/null 2>&1; then
      DB_READY=1
      break
    fi
    sleep 2
  done
  if [[ "$DB_READY" -ne 1 ]]; then
    echo "ERROR: il database non e diventato pronto nei tempi previsti." >&2
    exit 1
  fi
else
  "${c[@]}" up -d --wait db
fi
"${c[@]}" exec -T db sh -s < scripts/ensure_db_password.sh
"${c[@]}" exec -T db psql -X -v ON_ERROR_STOP=1 -U trustlog -d trustlog -f /bootstrap/migrate.sql
"${c[@]}" up -d backend

for _ in $(seq 1 30); do
  if "${c[@]}" exec -T backend python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/console/', timeout=2)" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

printf '%s\n' "${TRUSTLOG_DEMO_ADMIN_PASS:-DemoAdmin2026!}" | "${c[@]}" exec -T backend python -m app.infrastructure.create_admin --login "${TRUSTLOG_DEMO_ADMIN_USER:-demo-admin}" --password-stdin --if-missing
"${c[@]}" exec -T backend python -m app.infrastructure.seed_demo "$mode"
url="http://127.0.0.1:$TRUSTLOG_HTTP_PORT/console/"
echo ""
echo "TrustLog pronto: $url"

if [[ -z "${TRUSTLOG_NO_BROWSER:-}" ]] && command -v xdg-open >/dev/null; then
    nohup xdg-open "$url" >/dev/null 2>&1 </dev/null &
    sleep 2
fi