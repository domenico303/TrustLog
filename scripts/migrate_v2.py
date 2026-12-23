"""Apply the TrustLog V2 migration through the Compose PostgreSQL service."""

import argparse
import hashlib
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "database" / "migrations"


def migration_sql() -> str:
    initial = (MIGRATIONS / "001_test_acquisition.sql").read_text(encoding="utf-8-sig")
    migration = (MIGRATIONS / "002_v2.sql").read_text(encoding="utf-8-sig")
    checksum = hashlib.sha256(migration.encode("utf-8")).hexdigest()

    # The transaction lock serializes concurrent runs on the same database.
    return rf"""
BEGIN;
SET LOCAL search_path TO public;
SELECT pg_advisory_xact_lock(43002);

DO $check$
BEGIN
    IF (to_regclass('public.submissions') IS NULL)
       <> (to_regclass('public.events') IS NULL) THEN
        RAISE EXCEPTION 'Incomplete V1 schema: expected both submissions and events';
    END IF;
END;
$check$;

SELECT to_regclass('public.submissions') IS NULL AS needs_v1 \gset
\if :needs_v1
{initial}
\endif

CREATE TABLE IF NOT EXISTS public.schema_migrations (
    version INTEGER PRIMARY KEY,
    checksum TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

DO $check$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.schema_migrations
        WHERE version = 2 AND checksum <> '{checksum}'
    ) THEN
        RAISE EXCEPTION 'Version 2 already recorded with a different checksum';
    END IF;
END;
$check$;

SELECT NOT EXISTS (
    SELECT 1 FROM public.schema_migrations WHERE version = 2
) AS needs_v2 \gset
\if :needs_v2
{migration}
INSERT INTO public.schema_migrations (version, checksum) VALUES (2, '{checksum}');
\endif
COMMIT;
\if :needs_v2
\echo OK: migration 002 applied
\else
\echo OK: migration 002 already applied
\endif
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, choices=("trustlog_test", "trustlog"))
    args = parser.parse_args()

    command = [
        "docker", "compose", "exec", "-T", "db",
        "psql", "-X", "-v", "ON_ERROR_STOP=1",
        "-U", "trustlog", "-d", args.database,
    ]
    return subprocess.run(command, cwd=ROOT, input=migration_sql().encode("utf-8")).returncode


if __name__ == "__main__":
    raise SystemExit(main())
