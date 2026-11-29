"""The `pg-retrieve` command."""

from __future__ import annotations

import argparse
import os
import sys

import psycopg

from pg_retrieve.db import migrations

DEFAULT_SCHEMA = "pg_retrieve"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pg-retrieve")
    sub = parser.add_subparsers(dest="command", required=True)
    mig = sub.add_parser(
        "migrate",
        help="apply pending schema migrations",
        description="Connects with the libpq variables (PGHOST, PGUSER, ...) "
        "or --dsn, and migrates the schema in PGR_DATABASE__SCHEMA "
        f"(default {DEFAULT_SCHEMA}).",
    )
    mig.add_argument("--dsn", default="", help="libpq connection string; default: environment")
    mig.add_argument("--schema", default=os.environ.get("PGR_DATABASE__SCHEMA", DEFAULT_SCHEMA))
    mig.add_argument("--check", action="store_true", help="only report pending migrations")
    args = parser.parse_args(argv)

    try:
        with psycopg.connect(args.dsn, autocommit=True) as conn:
            if args.check:
                state = migrations.status(conn, args.schema)
                for m in state.pending:
                    print(f"pending {m.version:04d}_{m.name}")
                print("current" if state.current else f"{len(state.pending)} pending")
                return 0 if state.current else 1
            for m in migrations.migrate(conn, args.schema):
                print(f"applied {m.version:04d}_{m.name}")
            print("current")
            return 0
    except (migrations.MigrationError, psycopg.Error) as exc:
        print(f"pg-retrieve migrate: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
