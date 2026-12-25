"""Exercise schema releases in a rolled-back schema in an explicitly named test database."""
import os
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.database.config import resolve_database_url
from app.database.release_schema import verify_release_schema
from app.maintenance_schema import release_schema
from app.models import Base


def main():
    url = os.environ.get("CONFIDENCE_TEST_DATABASE_URL", "")
    try:
        parsed = make_url(url)
        if (parsed.get_backend_name() not in {"postgres", "postgresql"} or not parsed.host
                or not (parsed.database or "").endswith("_test")):
            raise ValueError("A PostgreSQL database ending in _test is required.")
        engine = create_engine(resolve_database_url(url), pool_pre_ping=True)
    except Exception:
        print("Set CONFIDENCE_TEST_DATABASE_URL to a disposable PostgreSQL database ending in _test.")
        return 1
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                # PostgreSQL DDL is transactional. The random schema is rolled back.
                name = "confidence_check_" + uuid4().hex
                connection.execute(text(f'CREATE SCHEMA "{name}"'))
                connection.execute(text(f'SET LOCAL search_path TO "{name}"'))
                release_schema(connection, bootstrap_empty=True)
                verify_release_schema(connection, Base.metadata)
                release_schema(connection)
                verify_release_schema(connection, Base.metadata)
            finally:
                transaction.rollback()
    except Exception as exc:
        print("PostgreSQL release check failed (" + type(exc).__name__ + ").")
        return 1
    finally:
        engine.dispose()
    print("PostgreSQL bootstrap and repeat release checks passed; test schema rolled back.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
