"""Checks and controlled PostgreSQL schema releases."""
from hashlib import sha256
from pathlib import Path
import re

from sqlalchemy import inspect, text

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
LEDGER = "confidence_schema_migrations"


def migration_manifest() -> dict[str, str]:
    files = sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql"))
    if not files:
        raise RuntimeError("Migration files are missing.")
    return {path.name: sha256(path.read_bytes()).hexdigest() for path in files}


def migration_body(path: Path) -> str:
    # The release runner owns the transaction. Existing scripts may wrap it.
    sql = path.read_text(encoding="utf-8-sig")
    sql = re.sub(r"(?im)^\s*(?:BEGIN|COMMIT)\s*;\s*$", "", sql)
    return sql.strip()


def verify_model_columns(connection, metadata) -> None:
    inspector = inspect(connection)
    tables = set(inspector.get_table_names())
    missing = []
    for table in metadata.sorted_tables:
        if table.name not in tables:
            missing.append(table.name)
            continue
        columns = {column["name"] for column in inspector.get_columns(table.name)}
        missing.extend(f"{table.name}.{column.name}" for column in table.columns if column.name not in columns)
    if missing:
        raise RuntimeError("Database schema is missing required objects: " + ", ".join(missing[:20]))


def verify_release_schema(connection, metadata) -> None:
    if not inspect(connection).has_table(LEDGER):
        raise RuntimeError("Database migration ledger is missing. Run the controlled schema release first.")
    applied = dict(connection.execute(text(f"SELECT filename, checksum FROM {LEDGER}")).all())
    expected = migration_manifest()
    if applied != expected:
        raise RuntimeError("Database migrations are pending or checksums differ. Review the schema release.")
    verify_model_columns(connection, metadata)
