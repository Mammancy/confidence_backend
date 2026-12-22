"""Shared, atomic fixed-window rate limits for PostgreSQL and SQLite."""
import hashlib
import hmac
import logging
import random
import time
from collections.abc import Callable

from fastapi import Depends, HTTPException, Request
from sqlalchemy import delete, select, tuple_
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.database.session import get_db
from app.dependencies.auth import get_current_user
from app.models.rate_limit import RateLimitBucket
from app.models.user import User

logger = logging.getLogger(__name__)


def consume(db: Session, *, scope: str, identity: str, limit: int, window: int, now: int | None = None) -> None:
    if limit < 1 or window < 1:
        raise ValueError("Rate limit and window must be positive.")
    now = int(time.time()) if now is None else now
    start = now - now % window
    subject = hmac.new(get_settings().jwt_secret_key.encode(), identity.encode(), hashlib.sha256).hexdigest()
    table = RateLimitBucket.__table__
    insert = {"postgresql": postgres_insert, "sqlite": sqlite_insert}.get(db.get_bind().dialect.name)
    if insert is None:
        raise RuntimeError("Rate limiting requires PostgreSQL or SQLite.")
    statement = insert(table).values(scope=scope, subject=subject, window_start=start, expires_at=start + window, hits=1)
    statement = statement.on_conflict_do_update(
        index_elements=[table.c.scope, table.c.subject, table.c.window_start],
        set_={"hits": table.c.hits + 1},
        where=table.c.hits < limit,
    ).returning(table.c.hits)
    try:
        hits = db.execute(statement).scalar_one_or_none()
        # Bound cleanup work and retain expired buckets for at most an additional day
        # under sustained traffic. Operators can also prune them on a schedule.
        if random.randrange(1000) == 0:
            expired = select(table.c.scope, table.c.subject, table.c.window_start).where(
                table.c.expires_at < now - 86400
            ).limit(1000)
            db.execute(delete(table).where(tuple_(table.c.scope, table.c.subject, table.c.window_start).in_(expired)))
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.error("Rate limit storage unavailable for scope=%s", scope)
        raise HTTPException(status_code=503, detail="Service temporarily unavailable.") from None
    if hits is None:
        raise HTTPException(status_code=429, detail="Too many requests. Please try again later.",
                            headers={"Retry-After": str(max(1, start + window - now))})


def ip_limit(scope: str, limit: int, window: int) -> Callable:
    def dependency(request: Request, db: Session = Depends(get_db)) -> None:
        host = request.client.host if request.client else "unknown"
        consume(db, scope=scope, identity="ip:" + host, limit=limit, window=window)
    return dependency


def user_limit(scope: str, limit: int, window: int) -> Callable:
    def dependency(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> None:
        consume(db, scope=scope, identity="user:" + str(user.id), limit=limit, window=window)
    return dependency
