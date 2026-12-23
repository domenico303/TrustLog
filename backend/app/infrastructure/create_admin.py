"""``create-admin`` command: create an account of the V2 console (e.g. ``demo-admin``).

From backend/ (or inside the backend container)::

    python -m app.infrastructure.create_admin --login demo-admin
    python -m app.infrastructure.create_admin --login demo-admin --password-stdin < file

The password is asked twice without echo, or read from the first line of stdin.
Only the Argon2id hash is stored, through ``AdminStore.create_admin``
(feature/database). Uses the same ``PG*`` variables and ``DB_PASSWORD_FILE`` as the
backend.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys

from psycopg.errors import UniqueViolation

from app.application.ports.v2 import AdminStore
from app.application.use_cases.v2_admin_auth import AdminAuthentication
from app.application.use_cases.v2_audit_trail import LoggingAuditTrail
from app.infrastructure.bootstrap import ConfigurationError, open_pool, pg_connection_kwargs
from app.infrastructure.passwords import Argon2idPasswordHasher


def _password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().removesuffix("\n").removesuffix("\r")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat the password: "):
        raise SystemExit("The passwords do not match.")
    return first


def main(argv: list[str] | None = None, admin_store: AdminStore | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="create-admin", description="Create an account of the TrustLog V2 console."
    )
    parser.add_argument("--login", required=True)
    parser.add_argument("--password-stdin", action="store_true")
    parser.add_argument("--if-missing", action="store_true")
    args = parser.parse_args(argv)
    pool = None
    if admin_store is None:
        from app.adapters.persistence.v2 import PostgresAdminStore

        try:
            pool = open_pool(pg_connection_kwargs(os.environ))
        except ConfigurationError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        admin_store = PostgresAdminStore(pool)
    try:
        if args.if_missing and admin_store.by_login(args.login) is not None:
            print("Account already exists.")
            return 0
        auth = AdminAuthentication(admin_store, Argon2idPasswordHasher(), LoggingAuditTrail())
        try:
            admin = auth.create_admin(args.login, _password(args.password_stdin))
        except UniqueViolation as exc:
            if args.if_missing and exc.diag.constraint_name == "admins_login_key":
                print("Account already exists.")
                return 0
            raise
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        print(f"Account created: {admin.login} (id {admin.admin_id}, active={admin.active})")
        return 0
    finally:
        if pool is not None:
            pool.close()


if __name__ == "__main__":
    raise SystemExit(main())
