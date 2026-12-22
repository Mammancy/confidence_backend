"""Optional real-world communication practice with private reflections."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.models.world_mission import WorldMission
from app.services.rate_limit_service import user_limit

router = APIRouter(prefix="/world-missions", tags=["world-missions"])
CATALOG = {
    "greeting": ("Friendly greeting", "When it feels comfortable, greet someone you already know and ask one follow-up question."),
    "clarify": ("Clarify a request", "Ask a trusted colleague or friend to clarify one detail of a request."),
    "explain": ("Explain an idea", "Explain a small idea to someone you trust using one reason and one example."),
    "thanks": ("Express appreciation", "Thank someone for a specific action and describe its impact."),
    "meeting": ("Share a meeting update", "In a suitable meeting, share a brief update and one next step."),
    "ask": ("Make a polite request", "Make a low-stakes request to someone you know. Accept their answer."),
}


class MissionUpdate(BaseModel):
    reflection: str | None = Field(default=None, max_length=1000)


def view(mission: WorldMission) -> dict:
    title, prompt = CATALOG.get(mission.mission_key, ("Archived mission", ""))
    return {"id": mission.id, "key": mission.mission_key, "title": title, "prompt": prompt,
            "status": mission.status, "reflection": mission.reflection or "",
            "assigned_at": mission.assigned_at, "completed_at": mission.completed_at}


@router.get("/")
def list_missions(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    assigned = {m.mission_key: m for m in db.scalars(select(WorldMission).where(
        WorldMission.user_id == current_user.id))}
    return {"missions": [view(assigned[key]) if key in assigned else
                         {"key": key, "title": title, "prompt": prompt, "status": "available"}
                         for key, (title, prompt) in CATALOG.items()]}


@router.post("/{key}/assign", dependencies=[Depends(user_limit("mission-assign", 30, 3600))])
def assign_mission(key: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    if key not in CATALOG:
        raise HTTPException(status_code=404, detail="Mission not found.")
    query = select(WorldMission).where(WorldMission.user_id == current_user.id, WorldMission.mission_key == key)
    mission = db.scalar(query)
    if mission is None:
        mission = WorldMission(user_id=current_user.id, mission_key=key, status="assigned")
        db.add(mission)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            mission = db.scalar(query)
            if mission is None:
                raise
        db.refresh(mission)
    return view(mission)


@router.patch("/{mission_id}/complete")
def complete_mission(mission_id: int, payload: MissionUpdate, current_user: User = Depends(get_current_user),
                     db: Session = Depends(get_db)) -> dict:
    mission = db.get(WorldMission, mission_id)
    if mission is None or mission.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Mission not found.")
    if mission.status != "completed":
        mission.status = "completed"
        mission.completed_at = datetime.now(timezone.utc)
    if payload.reflection is not None:
        mission.reflection = payload.reflection.strip() or None
    db.commit()
    db.refresh(mission)
    return view(mission)
