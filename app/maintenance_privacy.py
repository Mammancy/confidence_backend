"""Run pending private audio cleanup from an operator-controlled job."""
from app.database.session import SessionLocal
from app.services.privacy_service import retry_audio_deletions


def main() -> None:
    with SessionLocal() as db:
        pending = retry_audio_deletions(db)
    print(f"Audio cleanup batch: {pending} failed jobs remain in this batch.")
    if pending:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
