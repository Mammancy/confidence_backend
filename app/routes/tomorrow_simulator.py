"""Private event rehearsal using existing scenario records and ownership checks."""
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.auth import authenticated_session_id, get_current_user
from app.dependencies.entitlements import require_entitlement
from app.models.conversation_scenario import ConversationScenarioSession, ConversationScenarioTurn
from app.models.user import User
from app.schemas.conversation_scenario import ScenarioSessionCreate, ScenarioTurnRequest
from app.services.conversation_scenario_service import ConversationScenarioService
from app.services.rate_limit_service import user_limit

router = APIRouter(prefix="/tomorrow-simulator", tags=["tomorrow-simulator"])
SCENARIOS = {"job_interview", "airport_travel", "restaurant_order", "business_meeting",
             "academic_discussion", "social_introduction"}


class EventCreate(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    goal: str = Field(min_length=2, max_length=500)
    scenario_key: str = Field(max_length=80)
    scheduled_at: datetime | None = None


class EventSchedule(BaseModel):
    scheduled_at: datetime | None = None


def schedule_value(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise HTTPException(422, "Include a time zone for the event.")
    return value.astimezone(timezone.utc).isoformat()


class EventReflection(BaseModel):
    reflection: str = Field(min_length=1, max_length=1000)


class EventTurn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


def owned_event(db: Session, event_id: int, user_id: int) -> ConversationScenarioSession:
    event = db.get(ConversationScenarioSession, event_id)
    if event is None or event.user_id != user_id or not (event.scenario_context or {}).get("tomorrow"):
        raise HTTPException(status_code=404, detail="Event not found.")
    return event


def event_view(db: Session, event: ConversationScenarioSession) -> dict:
    details = (event.scenario_context or {}).get("tomorrow", {})
    turns = db.scalars(select(ConversationScenarioTurn).where(
        ConversationScenarioTurn.scenario_session_id == event.id
    ).order_by(ConversationScenarioTurn.step_number, ConversationScenarioTurn.id)).all()
    service = ConversationScenarioService(db)
    template = service._template(event.scenario_key)
    prompt = template.starter_prompt if event.current_step == 0 else service._next_prompt(template, event)
    if event.current_step == 0 and details.get("goal"):
        prompt = f"{prompt} Your goal: {details['goal'][:160]}"
    return {
        "next_prompt": prompt if event.status == "active" else "",
        "event_id": event.id, "title": details.get("title", ""), "goal": details.get("goal", ""),
        "reflection": details.get("reflection", ""), "scenario_key": event.scenario_key,
        "scheduled_at": details.get("scheduled_at"),
        "status": event.status, "current_step": event.current_step, "target_steps": event.target_steps,
        "created_at": event.created_at, "turns": [
            {"message": t.user_text, "reply": t.assistant_text, "feedback": t.feedback} for t in turns
        ],
    }


@router.post("/events", dependencies=[Depends(require_entitlement("tomorrow_simulator")), Depends(user_limit("tomorrow-create", 20, 3600))])
def create_event(payload: EventCreate, current_user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)) -> dict:
    title, goal = payload.title.strip(), payload.goal.strip()
    if len(title) < 2 or len(goal) < 2 or payload.scenario_key not in SCENARIOS:
        raise HTTPException(status_code=422, detail="Enter an event, goal and supported scenario.")
    result = ConversationScenarioService(db).start_session(
        ScenarioSessionCreate(session_id=authenticated_session_id(current_user), user_id=current_user.id,
                              scenario_key=payload.scenario_key),
        extra_context={"tomorrow": {"title": title, "goal": goal, "reflection": "",
                                    "scheduled_at": schedule_value(payload.scheduled_at)}},
    )
    return event_view(db, owned_event(db, result.scenario_session_id, current_user.id))


@router.get("/events")
def list_events(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    query = select(ConversationScenarioSession).where(
        ConversationScenarioSession.user_id == current_user.id,
        ConversationScenarioSession.scenario_context["tomorrow"]["title"].as_string().is_not(None),
    ).order_by(ConversationScenarioSession.id.desc()).limit(50)
    events = db.scalars(query).all()
    return {"events": [{"event_id": event.id, "title": event.scenario_context["tomorrow"]["title"],
                        "status": event.status, "scheduled_at": event.scenario_context["tomorrow"].get("scheduled_at")}
                       for event in events if (event.scenario_context or {}).get("tomorrow")]}


@router.patch("/events/{event_id}/schedule")
def update_schedule(event_id: int, payload: EventSchedule, current_user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)) -> dict:
    event = owned_event(db, event_id, current_user.id)
    context = dict(event.scenario_context or {})
    context["tomorrow"] = {**context["tomorrow"], "scheduled_at": schedule_value(payload.scheduled_at)}
    event.scenario_context = context
    db.commit()
    db.refresh(event)
    return event_view(db, event)


@router.get("/events/{event_id}")
def get_event(event_id: int, current_user: User = Depends(get_current_user),
              db: Session = Depends(get_db)) -> dict:
    return event_view(db, owned_event(db, event_id, current_user.id))


@router.post("/events/{event_id}/turns", dependencies=[Depends(require_entitlement("tomorrow_simulator")), Depends(user_limit("tomorrow-turn", 60, 60))])
def add_turn(event_id: int, payload: EventTurn, current_user: User = Depends(get_current_user),
             db: Session = Depends(get_db)) -> dict:
    event = owned_event(db, event_id, current_user.id)
    message = payload.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="Enter a response.")
    if event.status != "active":
        raise HTTPException(status_code=409, detail="This rehearsal is complete.")
    result = ConversationScenarioService(db).respond(
        event.id, ScenarioTurnRequest(message=message), user_id=current_user.id,
    )
    return {"event": event_view(db, event), "next_prompt": result.next_prompt}


@router.delete("/events/{event_id}")
def delete_event(event_id: int, current_user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)) -> dict:
    event = owned_event(db, event_id, current_user.id)
    db.execute(delete(ConversationScenarioTurn).where(ConversationScenarioTurn.scenario_session_id == event.id))
    db.delete(event)
    db.commit()
    return {"success": True}


@router.patch("/events/{event_id}/reflection")
def save_reflection(event_id: int, payload: EventReflection, current_user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)) -> dict:
    event = owned_event(db, event_id, current_user.id)
    reflection = payload.reflection.strip()
    if not reflection:
        raise HTTPException(status_code=422, detail="Enter a reflection.")
    context = dict(event.scenario_context or {})
    context["tomorrow"] = {**context["tomorrow"], "reflection": reflection}
    event.scenario_context = context
    db.commit()
    db.refresh(event)
    return event_view(db, event)
