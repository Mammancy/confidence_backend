"""Resolve access from server-owned grants and the versioned plan catalog."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import MappingProxyType

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.access_grant import AccessGrant
from app.models.play_subscription import PlaySubscription
from app.models.user import User

CATALOG_VERSION = "v1"


@dataclass(frozen=True)
class Plan:
    id: str
    features: frozenset[str]


# Existing learning features remain available to free users. Reserved features
# require their own implementation and server-side checks before launch.
FREE_FEATURES = frozenset({
    "text_coaching", "voice_coaching", "lessons", "vocabulary", "pronunciation",
    "speaking_challenges", "learning_analytics", "community",
})
PREMIUM_FEATURES = FREE_FEATURES | frozenset({"tomorrow_simulator", "voice_time_machine"})
PLANS = MappingProxyType({
    "free": Plan("free", FREE_FEATURES),
    "premium": Plan("premium", PREMIUM_FEATURES),
})
KNOWN_FEATURES = PREMIUM_FEATURES


@dataclass(frozen=True)
class Entitlements:
    plan_id: str
    features: frozenset[str]
    expires_at: datetime | None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime) -> datetime:
    # SQLite drops timezone information for stored timestamps.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class EntitlementService:
    def __init__(self, db: Session):
        self.db = db

    def resolve(self, user_id: int) -> Entitlements:
        from app.services.play_billing_service import ACCESS_STATES
        now = utc_now()
        expiries = []
        grant = self.db.get(AccessGrant, user_id)
        if grant is not None and grant.plan_id == "premium" and as_utc(grant.expires_at) > now:
            expiries.append(as_utc(grant.expires_at))
        subscriptions = self.db.scalars(select(PlaySubscription).where(
            PlaySubscription.user_id == user_id, PlaySubscription.superseded.is_(False),
            PlaySubscription.state.in_(ACCESS_STATES)
        )).all()
        expiries.extend(as_utc(s.expires_at) for s in subscriptions
                        if s.expires_at is not None and as_utc(s.expires_at) > now)
        if expiries:
            return Entitlements("premium", PLANS["premium"].features, max(expiries))
        return Entitlements("free", PLANS["free"].features, None)

    def require_feature(self, user_id: int, feature: str) -> None:
        if feature not in KNOWN_FEATURES:
            raise ValueError("Unknown feature.")
        if feature not in self.resolve(user_id).features:
            raise HTTPException(status_code=403, detail="This feature requires additional access.")

    def grant_premium(self, user_id: int, expires_at: datetime) -> Entitlements:
        if expires_at.tzinfo is None:
            raise ValueError("Expiry must include a timezone.")
        expires_at = as_utc(expires_at)
        now = utc_now()
        if not now < expires_at <= now + timedelta(days=366):
            raise ValueError("Expiry must be in the next 366 days.")
        self._lock_user(user_id)
        grant = self.db.get(AccessGrant, user_id)
        if grant is None:
            grant = AccessGrant(user_id=user_id, plan_id="premium", expires_at=expires_at)
            self.db.add(grant)
        else:
            grant.plan_id = "premium"
            grant.expires_at = expires_at
        self.db.flush()
        return self.resolve(user_id)

    def revoke(self, user_id: int) -> None:
        self._lock_user(user_id)
        grant = self.db.get(AccessGrant, user_id)
        if grant is not None:
            self.db.delete(grant)
            self.db.flush()

    def _lock_user(self, user_id: int) -> None:
        user = self.db.scalar(select(User).where(User.id == user_id).with_for_update())
        if user is None or not user.is_active:
            raise ValueError("Active user not found.")
