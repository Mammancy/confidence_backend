from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.auth import authenticated_session_id, get_current_user
from app.models.user import User
from app.models.learning_analytics import LearningIssue
from app.services.rate_limit_service import user_limit
from app.schemas.learning_analytics import LearningAnalyticsResponse
from app.services.learning_analytics_service import LearningAnalyticsService

router = APIRouter(prefix="/learning-analytics", tags=["learning-analytics"])


@router.get("/", response_model=LearningAnalyticsResponse)
async def get_learning_analytics(
    session_id: str = Query(..., min_length=1),
    user_id: int | None = Query(default=None, ge=1),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> LearningAnalyticsResponse:
    return LearningAnalyticsService(db).get_analytics(
        session_id=authenticated_session_id(current_user),
        user_id=current_user.id,
    )


@router.delete("/issues/{issue_id}", dependencies=[Depends(user_limit("learning-issue-delete", 60, 3600))])
def remove_learning_issue(
    issue_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    result = db.execute(delete(LearningIssue).where(
        LearningIssue.id == issue_id,
        LearningIssue.user_id == current_user.id,
        LearningIssue.session_id == authenticated_session_id(current_user),
    ))
    if not result.rowcount:
        raise HTTPException(status_code=404, detail="Learning issue not found.")
    db.commit()
    return {"removed": True}
