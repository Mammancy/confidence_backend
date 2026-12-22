from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.admin_auth import get_admin_user, require_admin_csrf
from app.dependencies.auth import get_current_user
from app.models.admin_audit_log import AdminAuditLog
from app.models.user import User
from app.services.entitlement_service import CATALOG_VERSION, Entitlements, EntitlementService

router = APIRouter(tags=["access"])


class AccessResponse(BaseModel):
    catalog_version: str
    plan_id: Literal["free", "premium"]
    features: list[str]
    expires_at: datetime | None


class GrantRequest(BaseModel):
    expires_at: datetime


def _response(access: Entitlements) -> AccessResponse:
    return AccessResponse(catalog_version=CATALOG_VERSION, plan_id=access.plan_id,
                          features=sorted(access.features), expires_at=access.expires_at)


@router.get("/access/me", response_model=AccessResponse)
def my_access(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _response(EntitlementService(db).resolve(user.id))


@router.get("/admin/access/{user_id}", response_model=AccessResponse)
def admin_access(user_id: int, admin: User = Depends(get_admin_user), db: Session = Depends(get_db)):
    if db.get(User, user_id) is None:
        raise HTTPException(status_code=404, detail="User not found.")
    return _response(EntitlementService(db).resolve(user_id))


@router.put("/admin/access/{user_id}", response_model=AccessResponse)
def grant_access(user_id: int, payload: GrantRequest, admin: User = Depends(get_admin_user),
                 csrf: None = Depends(require_admin_csrf), db: Session = Depends(get_db)):
    if user_id == admin.id:
        raise HTTPException(status_code=403, detail="Administrators cannot grant themselves access.")
    try:
        access = EntitlementService(db).grant_premium(user_id, payload.expires_at)
        db.add(AdminAuditLog(admin_user_id=admin.id, action="premium_access_granted",
                             target_type="user", target_id=user_id,
                             metadata_json={"expires_at": access.expires_at.isoformat()}))
        db.commit()
        return _response(access)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/admin/access/{user_id}", response_model=AccessResponse)
def revoke_access(user_id: int, admin: User = Depends(get_admin_user),
                  csrf: None = Depends(require_admin_csrf), db: Session = Depends(get_db)):
    try:
        service = EntitlementService(db)
        service.revoke(user_id)
        db.add(AdminAuditLog(admin_user_id=admin.id, action="premium_access_revoked",
                             target_type="user", target_id=user_id))
        db.commit()
        return _response(service.resolve(user_id))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
