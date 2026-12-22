"""Recheck stored Play subscriptions from an operator-controlled job."""
import argparse

from sqlalchemy import select

from app.database.session import SessionLocal
from app.models.play_subscription import PlaySubscription
from app.services.play_billing_service import PlayBillingService, PlayInvalid, PlayUnavailable, TokenCipher


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    failures = 0
    with SessionLocal() as db:
        rows = db.execute(select(PlaySubscription.token_hash, PlaySubscription.user_id,
                                 PlaySubscription.encrypted_token)
                          .where(PlaySubscription.superseded.is_(False))
                          .order_by(PlaySubscription.verified_at).limit(max(1, min(args.limit, 1000)))).all()
        cipher = TokenCipher()
        service = PlayBillingService(db, cipher=cipher)
        try:
            for _, user_id, encrypted in rows:
                try:
                    service.verify(user_id, cipher.decrypt(encrypted))
                except (PlayInvalid, PlayUnavailable):
                    db.rollback()
                    failures += 1
        finally:
            service.close()
    print(f"Play reconciliation checked {len(rows)} records; {failures} failed.")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
