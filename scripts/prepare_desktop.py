"""Prepare the local demo inside the backend image before Compose mounts its secrets."""
import fcntl
import os
from pathlib import Path

import init_demo_secrets
import migrate_v2
import migrate_v3


def main():
    directory = Path("/bootstrap")
    with (directory / "prepare.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if init_demo_secrets.main():
            return 1
        sql = migrate_v2.migration_sql() + "\n" + migrate_v3.migration_sql()
        temporary = directory / "migrate.tmp"
        temporary.write_text(sql, encoding="utf-8")
        os.replace(temporary, directory / "migrate.sql")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
