import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.database.session import get_db
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.services.entitlement_service import EntitlementService
from app.services.play_billing_service import (
    PlayBillingService, PlayInvalid, PlayUnavailable, get_or_create_account_id, configured,
)
from app.services.rate_limit_service import user_limit
from app.services.play_notifications import handle_notification, verify_push_identity

router = APIRouter(prefix="/billing/play", tags=["play-billing"])


class VerifyPurchase(BaseModel):
    purchase_token: str = Field(min_length=1, max_length=4096)


@router.get("/config")
def play_config(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not configured():
        return {"enabled": False}
    settings = get_settings()
    try:
        binding = get_or_create_account_id(db, user.id)
    except PlayUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"enabled": True, "package_name": settings.play_package_name,
            "product_id": settings.play_premium_product_id, "account_id": binding}


@router.post("/notifications", status_code=204)
async def play_notifications(request: Request, db: Session = Depends(get_db)):
    authorization = request.headers.get("authorization", "")
    if not authorization.startswith("Bearer ") or len(authorization) > 8192:
        raise HTTPException(status_code=401, detail="Notification authentication required.")
    try:
        await run_in_threadpool(verify_push_identity, authorization[7:])
    except PlayInvalid as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except PlayUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 70000:
            raise HTTPException(status_code=413, detail="Notification is too large.")
    try:
        envelope = json.loads(body)
        await run_in_threadpool(handle_notification, db, envelope)
    except (ValueError, PlayInvalid) as exc:
        raise HTTPException(status_code=400, detail="Invalid notification.") from exc
    except PlayUnavailable as exc:
        raise HTTPException(status_code=503, detail="Play verification unavailable.") from exc
    return Response(status_code=204)


@router.post("/verify", dependencies=[Depends(user_limit("play-verify", 20, 900))])
def verify_purchase(payload: VerifyPurchase, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    service = None
    try:
        service = PlayBillingService(db)
        record = service.verify(user.id, payload.purchase_token)
        return {"state": record.state, "expires_at": record.expires_at,
                "plan_id": EntitlementService(db).resolve(user.id).plan_id}
    except PlayInvalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PlayUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    finally:
        if service:
            service.close()
