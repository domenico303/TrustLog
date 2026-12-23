"""Upgrade an empty or V2 TrustLog database through the Compose PostgreSQL service."""

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "database" / "migrations"
V3_MIGRATIONS = ((3, "003_audit.sql"), (4, "004_reports.sql"))


def migration_step(version: int, filename: str) -> str:
    source = (MIGRATIONS / filename).read_text(encoding="utf-8-sig")
    checksum = hashlib.sha256(source.encode("utf-8")).hexdigest()
    return rf"""
DO $check$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.schema_migrations
        WHERE version = {version} AND checksum <> '{checksum}'
    ) THEN
        RAISE EXCEPTION 'Migration {filename} already recorded with a different checksum';
    END IF;
END;
$check$;

SELECT NOT EXISTS (
    SELECT 1 FROM public.schema_migrations WHERE version = {version}
) AS needs_{version} \gset
\if :needs_{version}
{source}
INSERT INTO public.schema_migrations (version, checksum)
VALUES ({version}, '{checksum}');
\endif
"""


def migration_sql() -> str:
    steps = [migration_step(version, name) for version, name in V3_MIGRATIONS]
    return "\n".join([
        "BEGIN;",
        "SET LOCAL search_path TO public;",
        "SELECT pg_advisory_xact_lock(43002);",
        *steps,
        "COMMIT;",
    ])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, choices=("trustlog_test", "trustlog"))
    args = parser.parse_args()

    v2 = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "migrate_v2.py"),
         "--database", args.database],
        cwd=ROOT,
    )
    if v2.returncode != 0:
        return v2.returncode

    command = [
        "docker", "compose", "exec", "-T", "db",
        "psql", "-X", "-v", "ON_ERROR_STOP=1",
        "-U", "trustlog", "-d", args.database,
    ]
    result = subprocess.run(command, cwd=ROOT, input=migration_sql().encode("utf-8"))
    if result.returncode == 0:
        print(f"OK: migrations 003 and 004 verified on {args.database}.")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
