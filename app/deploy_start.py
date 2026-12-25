"""Start the hosted service after verifying its release schema.

An explicitly enabled bootstrap may initialize an empty PostgreSQL database.
Existing databases are verified only. Schema upgrades remain a release operation.
"""
import os

from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url

from app.database.config import resolve_database_url
from app.database.release_schema import verify_release_schema
from app.maintenance_schema import release_schema
from app.models import Base


def prepare_schema(url: str, bootstrap: bool = False) -> None:
    parsed = make_url(url)
    if parsed.get_backend_name() not in {"postgres", "postgresql"} or not parsed.host or not parsed.database:
        raise ValueError("PostgreSQL required")
    engine = create_engine(resolve_database_url(url), pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            if bootstrap and not inspect(connection).get_table_names():
                release_schema(connection, bootstrap_empty=True)
            else:
                verify_release_schema(connection, Base.metadata)
    finally:
        engine.dispose()


def main():
    try:
        prepare_schema(os.environ.get("DATABASE_URL", ""),
                       os.environ.get("CONFIDENCE_BOOTSTRAP_EMPTY", "").lower() == "true")
        port = int(os.environ.get("PORT", "8000"))
        if not 1 <= port <= 65535:
            raise ValueError("Invalid port")
    except Exception as exc:
        print("Hosted schema preparation failed (" + type(exc).__name__ + ").", flush=True)
        return 1
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=port, access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
