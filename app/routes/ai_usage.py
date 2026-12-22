from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.admin_auth import get_admin_user
from app.dependencies.auth import get_current_user
from app.models.ai_usage import AIUsageBucket, AIUsageRecord
from app.models.user import User
from app.services.ai_usage_service import AIUsageTracker, utc_now

router = APIRouter(tags=["ai-usage"])


@router.get("/ai-usage/me")
def my_usage(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        return AIUsageTracker(db, user.id).today()
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Account is inactive.") from exc


@router.get("/admin/ai-usage/summary")
def usage_summary(days: int = Query(7, ge=1, le=31), admin: User = Depends(get_admin_user),
                  db: Session = Depends(get_db)):
    end = utc_now().date()
    start = end - timedelta(days=days - 1)
    rows = db.execute(select(
        AIUsageRecord.plan_id, AIUsageRecord.provider, AIUsageRecord.model, AIUsageRecord.status,
        func.count(AIUsageRecord.id),
        func.sum(func.coalesce(AIUsageRecord.attempts, AIUsageRecord.reserved_attempts)),
        func.sum(AIUsageRecord.charged_tokens),
    ).join(AIUsageBucket, AIUsageRecord.bucket_id == AIUsageBucket.id)
      .where(AIUsageBucket.usage_date >= start, AIUsageBucket.usage_date <= end)
      .group_by(AIUsageRecord.plan_id, AIUsageRecord.provider, AIUsageRecord.model, AIUsageRecord.status)).all()
    return {"from_date_utc": start.isoformat(), "to_date_utc": end.isoformat(),
            "groups": [{"plan_id": p, "provider": provider, "model": model, "status": status,
                        "records": count, "attempts": attempts, "charged_tokens": tokens}
                       for p, provider, model, status, count, attempts, tokens in rows]}
