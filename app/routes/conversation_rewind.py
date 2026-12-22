"""Private conversation branches for trying an alternative response."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.auth import authenticated_session_id, get_current_user
from app.models.conversation_scenario import ConversationScenarioSession, ConversationScenarioTurn
from app.models.user import User
from app.schemas.conversation_scenario import ScenarioTurnRequest
from app.services.conversation_scenario_service import ConversationScenarioService
from app.services.rate_limit_service import user_limit

router = APIRouter(prefix="/conversation-rewind", tags=["conversation-rewind"])


class RewindRequest(BaseModel):
    step_number: int = Field(ge=1, le=100)
    alternate_response: str = Field(min_length=1, max_length=2000)


def owned_session(db: Session, session_id: int, user_id: int) -> ConversationScenarioSession:
    session = db.get(ConversationScenarioSession, session_id)
    if session is None or session.user_id != user_id or (session.scenario_context or {}).get("tomorrow"):
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return session


def turns_for(db: Session, session_id: int) -> list[ConversationScenarioTurn]:
    return list(db.scalars(select(ConversationScenarioTurn).where(
        ConversationScenarioTurn.scenario_session_id == session_id
    ).order_by(ConversationScenarioTurn.step_number, ConversationScenarioTurn.id)))


@router.get("/sessions")
def list_sessions(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(ConversationScenarioSession).where(
        ConversationScenarioSession.user_id == current_user.id,
        ConversationScenarioSession.current_step > 0,
        ConversationScenarioSession.scenario_context["tomorrow"]["title"].as_string().is_(None),
    ).order_by(ConversationScenarioSession.id.desc()).limit(30))
    return {"sessions": [{"id": row.id, "title": (row.scenario_context or {}).get("title", row.scenario_key),
                          "status": row.status, "steps": row.current_step} for row in rows]}


@router.get("/sessions/{session_id}")
def get_session(session_id: int, current_user: User = Depends(get_current_user),
                db: Session = Depends(get_db)) -> dict:
    session = owned_session(db, session_id, current_user.id)
    service = ConversationScenarioService(db)
    template = service._template(session.scenario_key)
    prompt = template.starter_prompt if session.current_step == 0 else service._next_prompt(template, session)
    return {"id": session.id, "title": (session.scenario_context or {}).get("title", session.scenario_key),
            "status": session.status, "next_prompt": prompt if session.status == "active" else "", "turns": [
                {"step_number": turn.step_number, "message": turn.user_text,
                 "reply": turn.assistant_text, "feedback": turn.feedback} for turn in turns_for(db, session.id)
            ]}


@router.post("/sessions/{session_id}/branches", dependencies=[Depends(user_limit("rewind-branch", 20, 3600))])
def create_branch(session_id: int, payload: RewindRequest, current_user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)) -> dict:
    original = owned_session(db, session_id, current_user.id)
    turns = turns_for(db, original.id)
    selected = next((turn for turn in turns if turn.step_number == payload.step_number), None)
    alternate = payload.alternate_response.strip()
    if selected is None:
        raise HTTPException(status_code=404, detail="Conversation turn not found.")
    if not alternate:
        raise HTTPException(status_code=422, detail="Enter an alternative response.")
    branch = ConversationScenarioSession(
        session_id=authenticated_session_id(current_user), user_id=current_user.id,
        scenario_key=original.scenario_key, category=original.category, difficulty=original.difficulty,
        status="active", current_step=payload.step_number - 1, target_steps=original.target_steps,
        scenario_context={**(original.scenario_context or {}), "rewind": {
            "source_session_id": original.id, "source_step": payload.step_number}},
    )
    db.add(branch)
    db.flush()
    for turn in turns:
        if turn.step_number >= payload.step_number:
            break
        db.add(ConversationScenarioTurn(scenario_session_id=branch.id, user_text=turn.user_text,
               assistant_text=turn.assistant_text, feedback=turn.feedback, step_number=turn.step_number))
    result = ConversationScenarioService(db).respond(
        branch.id, ScenarioTurnRequest(message=alternate), user_id=current_user.id)
    return {"branch_id": branch.id, "completed": result.completed, "next_prompt": result.next_prompt,
            "original": {"message": selected.user_text, "reply": selected.assistant_text, "feedback": selected.feedback},
            "alternative": {"message": alternate, "reply": result.assistant_reply, "feedback": result.feedback}}
