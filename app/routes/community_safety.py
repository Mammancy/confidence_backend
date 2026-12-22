from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.admin_auth import get_admin_user, require_admin_csrf
from app.dependencies.auth import get_current_user
from app.models.community_safety import CommunityBlock, CommunityReport
from app.models.user import User
from app.services.admin_audit_service import AdminAuditService
from app.services.rate_limit_service import user_limit

router = APIRouter(prefix="/community-safety", tags=["community-safety"])
admin_router = APIRouter(prefix="/admin/community-reports", tags=["admin-community-reports"])


class ReportCreate(BaseModel):
    subject_id: int = Field(ge=1)
    reason: Literal["harassment", "spam", "unsafe_content", "impersonation", "other"]
    details: str | None = Field(default=None, max_length=1000)


class ReportStatus(BaseModel):
    status: Literal["open", "resolved", "dismissed"]


def require_other_user(db: Session, subject_id: int, user_id: int) -> None:
    if subject_id == user_id or db.get(User, subject_id) is None:
        raise HTTPException(status_code=404, detail="Learner not found.")


@router.get("/blocks")
def list_blocks(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    return {"blocked_user_ids": list(db.scalars(select(CommunityBlock.blocked_id).where(
        CommunityBlock.blocker_id == user.id)))}


@router.post("/blocks/{subject_id}", dependencies=[Depends(user_limit("community-block", 30, 3600))])
def block_user(subject_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    require_other_user(db, subject_id, user.id)
    query = select(CommunityBlock).where(CommunityBlock.blocker_id == user.id, CommunityBlock.blocked_id == subject_id)
    if db.scalar(query) is None:
        db.add(CommunityBlock(blocker_id=user.id, blocked_id=subject_id))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if db.scalar(query) is None:
                raise
    return {"success": True}


@router.delete("/blocks/{subject_id}")
def unblock_user(subject_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    db.execute(delete(CommunityBlock).where(CommunityBlock.blocker_id == user.id,
                                            CommunityBlock.blocked_id == subject_id))
    db.commit()
    return {"success": True}


@router.post("/reports", dependencies=[Depends(user_limit("community-report", 10, 3600))])
def report_user(payload: ReportCreate, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)) -> dict:
    require_other_user(db, payload.subject_id, user.id)
    report = CommunityReport(reporter_id=user.id, subject_id=payload.subject_id, reason=payload.reason,
                             details=(payload.details or "").strip() or None, status="open")
    db.add(report)
    db.commit()
    return {"success": True, "report_id": report.id}


@admin_router.get("/")
def list_reports(status: str = Query("open", pattern="^(open|resolved|dismissed)$"),
                 limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0),
                 admin: User = Depends(get_admin_user), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(CommunityReport).where(CommunityReport.status == status)
                      .order_by(CommunityReport.id.desc()).offset(offset).limit(limit))
    return {"reports": [{"id": r.id, "reporter_id": r.reporter_id, "subject_id": r.subject_id,
                         "reason": r.reason, "details": r.details, "status": r.status,
                         "created_at": r.created_at} for r in rows]}


@admin_router.patch("/{report_id}")
def review_report(report_id: int, payload: ReportStatus, request: Request,
                  admin: User = Depends(get_admin_user), csrf: None = Depends(require_admin_csrf),
                  db: Session = Depends(get_db)) -> dict:
    report = db.get(CommunityReport, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found.")
    report.status = payload.status
    db.commit()
    AdminAuditService(db).log(admin_user=admin, action="community_report_reviewed", request=request,
                              target_type="community_report", target_id=report_id,
                              metadata={"status": payload.status})
    return {"success": True}
