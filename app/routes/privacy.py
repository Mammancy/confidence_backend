from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.auth import get_current_user
from app.models.memory import Memory
from app.models.memory_summary import MemorySummary
from app.models.user import User
from app.schemas.privacy import PrivacySettingsResponse, PrivacySettingsUpdate
from app.services.privacy_service import clear_learning_memories
from app.services.rate_limit_service import user_limit

router = APIRouter(prefix="/privacy", tags=["privacy"])


@router.get("/settings", response_model=PrivacySettingsResponse)
def privacy_settings(user: User = Depends(get_current_user)):
    return PrivacySettingsResponse(memory_enabled=user.memory_enabled,
                                   public_profile_visible=user.public_profile_visible)


@router.patch("/settings", response_model=PrivacySettingsResponse)
def update_privacy_settings(payload: PrivacySettingsUpdate, user: User = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    if payload.memory_enabled is not None:
        user.memory_enabled = payload.memory_enabled
        if not payload.memory_enabled:
            db.flush()
            clear_learning_memories(db, user.id)
    if payload.public_profile_visible is not None:
        user.public_profile_visible = payload.public_profile_visible
    db.commit()
    return PrivacySettingsResponse(memory_enabled=user.memory_enabled,
                                   public_profile_visible=user.public_profile_visible)


@router.get("/memories")
def list_memories(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                  user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    memories = db.scalars(select(Memory).where(Memory.user_id == user.id)
                          .order_by(Memory.id.desc()).offset(offset).limit(limit)).all()
    summaries = db.scalars(select(MemorySummary).where(MemorySummary.user_id == user.id)
                           .order_by(MemorySummary.id.desc()).offset(offset).limit(limit)).all()
    return {
        "memories": [{"id": m.id, "key": m.key, "value": m.value} for m in memories],
        "summaries": [{"id": s.id, "summary": s.summary, "type": "learning_progress"} for s in summaries],
        "limit": limit, "offset": offset,
    }


@router.delete("/memories", dependencies=[Depends(user_limit("clear-memories", 10, 900))])
def delete_memories(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    clear_learning_memories(db, user.id)
    db.commit()
    return {"success": True, "message": "Saved learning memories cleared."}
