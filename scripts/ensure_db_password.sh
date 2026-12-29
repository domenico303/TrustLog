#!/usr/bin/env sh
set -eu

password=$(tr -d '\r\n' < /run/secrets/db_password)

if [ -z "$password" ]; then
    echo "ERROR: Password PostgreSQL vuota." >&2
    exit 1
fi

export PGPASSWORD="$password"
export PGCONNECT_TIMEOUT=5
export LC_ALL=C

check_auth() {
    psql -X -w -h db -U trustlog -d trustlog \
        -v ON_ERROR_STOP=1 -Atqc 'SELECT 1'
}

if result=$(check_auth 2>&1); then
    echo "OK: Autenticazione PostgreSQL valida."
    exit 0
fi

case "$result" in
    *"password authentication failed"*)
        echo "Riallineamento password PostgreSQL..."
        ;;
    *)
        printf '%s\n' "$result" >&2
        exit 1
        ;;
esac

printf '%s\n%s\n' "$password" "$password" |
    psql -X -w -h /var/run/postgresql \
        -U trustlog -d trustlog \
        -v ON_ERROR_STOP=1 \
        -c '\password trustlog'

check_auth >/dev/null

echo "OK: Password PostgreSQL riallineata."