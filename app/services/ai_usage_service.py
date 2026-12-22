"""Daily AI budgets and durable reservations. No prompts or recordings are stored."""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.models.ai_usage import AIUsageBucket, AIUsageRecord
from app.services.entitlement_service import EntitlementService, as_utc

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Budget:
    requests: int
    tokens: int
    concurrency: int


@dataclass(frozen=True)
class Reservation:
    id: str
    attempts: int


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def budget_for(plan_id: str) -> Budget:
    settings = get_settings()
    prefix = "ai_premium" if plan_id == "premium" else "ai_free"
    return Budget(
        max(0, min(2_000_000_000, getattr(settings, prefix + "_daily_requests"))),
        max(0, min(2_000_000_000, getattr(settings, prefix + "_daily_tokens"))),
        max(0, min(10000, getattr(settings, prefix + "_concurrency"))),
    )


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


class AIUsageTracker:
    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    def _lock(self) -> bool:
        # A write lock serializes reservations on PostgreSQL and SQLite.
        result = self.db.execute(text("UPDATE users SET id = id WHERE id = :id AND is_active = true"),
                                 {"id": self.user_id})
        return result.rowcount == 1

    def _expire(self, now: datetime) -> None:
        records = self.db.scalars(select(AIUsageRecord).where(
            AIUsageRecord.user_id == self.user_id, AIUsageRecord.status == "reserved"
        ).execution_options(populate_existing=True)).all()
        for record in records:
            if as_utc(record.lease_until) <= now:
                bucket = self.db.get(AIUsageBucket, record.bucket_id, populate_existing=True)
                if bucket is not None:
                    bucket.in_flight = max(0, bucket.in_flight - 1)
                record.status = "uncertain"
                record.attempts = record.reserved_attempts
                record.finished_at = now

    def reserve(self, *, tokens_per_attempt: int, max_attempts: int, provider: str,
                model: str, lease_seconds: float) -> Reservation | None:
        if tokens_per_attempt <= 0 or max_attempts <= 0:
            return None
        try:
            if not self._lock():
                self.db.rollback()
                return None
            now = utc_now()
            self._expire(now)
            self.db.flush()
            plan = EntitlementService(self.db).resolve(self.user_id).plan_id
            budget = budget_for(plan)
            bucket = self.db.scalar(select(AIUsageBucket).where(
                AIUsageBucket.user_id == self.user_id, AIUsageBucket.usage_date == now.date()
            ).execution_options(populate_existing=True))
            if bucket is None:
                bucket = AIUsageBucket(user_id=self.user_id, usage_date=now.date(),
                                       requests_used=0, tokens_used=0, in_flight=0)
                self.db.add(bucket)
                self.db.flush()
            active = sum(self.db.scalars(select(AIUsageBucket.in_flight).where(
                AIUsageBucket.user_id == self.user_id
            )).all())
            attempts = min(max_attempts, budget.requests - bucket.requests_used,
                           (budget.tokens - bucket.tokens_used) // tokens_per_attempt)
            if active >= budget.concurrency or attempts < 1:
                self.db.commit()
                return None
            record_id = str(uuid4())
            charged = attempts * tokens_per_attempt
            bucket.requests_used += attempts
            bucket.tokens_used += charged
            bucket.in_flight += 1
            self.db.add(AIUsageRecord(
                id=record_id, user_id=self.user_id, bucket_id=bucket.id, plan_id=plan,
                provider=provider[:100], model=model[:160], reserved_attempts=attempts,
                tokens_per_attempt=tokens_per_attempt, charged_tokens=charged, status="reserved",
                lease_until=now + timedelta(seconds=max(30, min(lease_seconds, 86400))),
            ))
            self.db.commit()
            return Reservation(record_id, attempts)
        except SQLAlchemyError:
            self.db.rollback()
            logger.error("AI usage reservation unavailable; external request skipped.")
            return None

    def finish(self, reservation: Reservation, attempts: int, usage: dict | None) -> None:
        try:
            if not self._lock():
                self.db.rollback()
                return
            record = self.db.get(AIUsageRecord, reservation.id, populate_existing=True)
            if record is None or record.user_id != self.user_id or record.status != "reserved":
                self.db.rollback()
                return
            bucket = self.db.get(AIUsageBucket, record.bucket_id)
            if bucket is None:
                self.db.rollback()
                return
            attempts = max(0, min(attempts, record.reserved_attempts))
            usage = usage or {}
            inp = _count(usage.get("prompt_tokens", usage.get("input_tokens")))
            out = _count(usage.get("completion_tokens", usage.get("output_tokens")))
            total = _count(usage.get("total_tokens"))
            known = total is not None or (inp is not None and out is not None)
            actual = max(total or 0, (inp or 0) + (out or 0)) if known else 0
            # Earlier attempts may have been billed even if they failed locally.
            charged = (max(0, attempts - 1) * record.tokens_per_attempt + actual
                       if attempts and known else attempts * record.tokens_per_attempt)
            bucket.requests_used = max(0, bucket.requests_used - (record.reserved_attempts - attempts))
            bucket.tokens_used = max(0, bucket.tokens_used - record.charged_tokens + charged)
            bucket.in_flight = max(0, bucket.in_flight - 1)
            record.attempts = attempts
            record.input_tokens = inp if known and attempts else None
            record.output_tokens = out if known and attempts else None
            record.charged_tokens = charged
            record.status = ("released" if not attempts else
                             "complete" if known and attempts == 1 else "uncertain")
            record.finished_at = utc_now()
            self.db.commit()
        except SQLAlchemyError:
            self.db.rollback()
            logger.error("AI usage settlement unavailable; reservation retained until lease expiry.")

    def today(self) -> dict:
        if not self._lock():
            self.db.rollback()
            raise ValueError("Active user not found.")
        now = utc_now()
        self._expire(now)
        self.db.flush()
        plan = EntitlementService(self.db).resolve(self.user_id).plan_id
        budget = budget_for(plan)
        bucket = self.db.scalar(select(AIUsageBucket).where(
            AIUsageBucket.user_id == self.user_id, AIUsageBucket.usage_date == now.date()
        ).execution_options(populate_existing=True))
        requests = bucket.requests_used if bucket else 0
        tokens = bucket.tokens_used if bucket else 0
        active = sum(self.db.scalars(select(AIUsageBucket.in_flight).where(
            AIUsageBucket.user_id == self.user_id
        )).all())
        self.db.commit()
        return {"date_utc": now.date().isoformat(), "plan_id": plan,
                "requests_used": requests, "tokens_used": tokens, "in_flight": active,
                "request_limit": budget.requests, "token_limit": budget.tokens,
                "concurrency_limit": budget.concurrency}
