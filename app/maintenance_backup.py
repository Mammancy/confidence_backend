"""Create and inspect a PostgreSQL custom-format backup using installed client tools."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess

from sqlalchemy.engine import make_url


def postgres_environment(url: str, base: dict) -> dict:
    parsed = make_url(url)
    if parsed.get_backend_name() not in {"postgres", "postgresql"} or not parsed.host or not parsed.database:
        raise ValueError("A PostgreSQL URL with a host and database is required.")
    if set(parsed.query) - {"sslmode"}:
        raise ValueError("Only the sslmode connection option is supported by this backup helper.")
    env = {key: value for key, value in base.items() if not key.startswith("PG")}
    env.update(PGHOST=parsed.host, PGDATABASE=parsed.database, PGCONNECT_TIMEOUT="15")
    if parsed.port:
        env["PGPORT"] = str(parsed.port)
    if parsed.username:
        env["PGUSER"] = parsed.username
    if parsed.password:
        env["PGPASSWORD"] = parsed.password
    if "sslmode" in parsed.query:
        env["PGSSLMODE"] = str(parsed.query["sslmode"])
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New backup file; must not already exist")
    args = parser.parse_args()
    dump, restore = shutil.which("pg_dump"), shutil.which("pg_restore")
    if not dump or not restore:
        print("PostgreSQL client tools pg_dump and pg_restore must be available.")
        return 1
    try:
        env = postgres_environment(os.environ.get("CONFIDENCE_BACKUP_DATABASE_URL", ""), os.environ)
    except Exception:
        print("Set a supported CONFIDENCE_BACKUP_DATABASE_URL in the secure environment.")
        return 1
    created = False
    try:
        with args.output.open("xb") as output:
            created = True
            subprocess.run([dump, "--format=custom", "--no-password"], env=env, stdout=output,
                           stderr=subprocess.DEVNULL, check=True)
        subprocess.run([restore, "--list", str(args.output)], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True)
    except Exception as exc:
        if created:
            args.output.unlink(missing_ok=True)
        print("Backup failed (" + type(exc).__name__ + "). No verified backup was created.")
        return 1
    print("Backup created and archive listing verified. Test restoration separately.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
