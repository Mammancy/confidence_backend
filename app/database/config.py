from pathlib import Path
from sqlalchemy.engine import make_url


def resolve_sqlite_url(database_url: str) -> str:
    """
    Normalize SQLite URLs for stable local development paths.
    Keeps absolute SQLite URLs as-is and resolves relative file paths.
    """
    if not database_url.startswith("sqlite:///"):
        return database_url

    raw_path = database_url.replace("sqlite:///", "", 1)
    if raw_path == ":memory:":
        return database_url

    db_path = Path(raw_path)
    if db_path.is_absolute():
        return database_url

    return f"sqlite:///{db_path.resolve()}"


def resolve_database_url(database_url: str) -> str:
    """Keep SQLite local URLs intact and route PostgreSQL URLs through Psycopg 3."""
    parsed = make_url(database_url)
    if parsed.drivername in {"postgres", "postgresql"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
        return parsed.render_as_string(hide_password=False)
    return resolve_sqlite_url(database_url)


def sqlite_connect_args(database_url: str) -> dict:
    if database_url.startswith("sqlite"):
        return {"check_same_thread": False}
    return {}

