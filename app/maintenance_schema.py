"""Run reviewed PostgreSQL migrations. No database connection is made without an explicit URL."""
import argparse
import os

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.database.config import resolve_database_url
from app.database.release_schema import (LEDGER, MIGRATIONS, migration_body, migration_manifest,
                                         verify_model_columns, verify_release_schema)
from app.models import Base


def release_schema(connection, *, bootstrap_empty=False, adopt_existing=False):
    # Serialize releases for this database until the transaction commits.
    connection.execute(text("SELECT pg_advisory_xact_lock(720451903)"))
    tables = set(inspect(connection).get_table_names())
    manifest = migration_manifest()
    if LEDGER not in tables:
        if bootstrap_empty and not tables:
            Base.metadata.create_all(connection)
        elif adopt_existing and {"users", "messages"}.issubset(tables):
            pass  # Explicit adoption requires a reviewed compatible baseline.
        else:
            raise RuntimeError("No migration ledger. Use --bootstrap-empty for a new database "
                               "or --adopt-existing for a reviewed existing schema.")
        connection.execute(text(f"CREATE TABLE {LEDGER} "
                                "(filename VARCHAR(200) PRIMARY KEY, checksum VARCHAR(64) NOT NULL, "
                                "applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)"))
    elif bootstrap_empty or adopt_existing:
        raise RuntimeError("Database already has a migration ledger; use --apply alone.")
    applied = dict(connection.execute(text(f"SELECT filename, checksum FROM {LEDGER}")).all())
    if any(manifest.get(name) != digest for name, digest in applied.items()):
        raise RuntimeError("Migration checksum mismatch or unknown migration.")
    for name, digest in manifest.items():
        if name in applied:
            continue
        sql = migration_body(MIGRATIONS / name)
        # Psycopg executes the reviewed multi-statement script inside this transaction.
        with connection.connection.driver_connection.cursor() as cursor:
            cursor.execute(sql, prepare=False)
        connection.execute(text(f"INSERT INTO {LEDGER} (filename, checksum) VALUES (:name, :digest)"),
                           {"name": name, "digest": digest})
    verify_release_schema(connection, Base.metadata)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="Verify the deployed schema without changes")
    action.add_argument("--apply", action="store_true", help="Apply pending reviewed SQL in one transaction")
    parser.add_argument("--bootstrap-empty", action="store_true")
    parser.add_argument("--adopt-existing", action="store_true")
    args = parser.parse_args()
    if (args.bootstrap_empty or args.adopt_existing) and not args.apply:
        parser.error("Bootstrap and adoption require --apply.")
    if args.bootstrap_empty and args.adopt_existing:
        parser.error("Choose bootstrap or adoption.")
    url = os.environ.get("CONFIDENCE_MIGRATION_DATABASE_URL", "")
    try:
        parsed = make_url(url)
        if parsed.get_backend_name() not in {"postgres", "postgresql"} or not parsed.host or not parsed.database:
            raise ValueError("PostgreSQL URL required.")
        engine = create_engine(resolve_database_url(url), pool_pre_ping=True)
        try:
            if args.apply:
                with engine.begin() as connection:
                    release_schema(connection, bootstrap_empty=args.bootstrap_empty, adopt_existing=args.adopt_existing)
            else:
                with engine.connect() as connection:
                    verify_release_schema(connection, Base.metadata)
        finally:
            engine.dispose()
    except RuntimeError as exc:
        print(str(exc))
        return 1
    except Exception as exc:
        # Database exceptions may contain credentials or SQL parameters.
        print("Schema release failed (" + type(exc).__name__ + "). Check the secured database logs.")
        return 1
    print("Schema release applied." if args.apply else "Schema verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
