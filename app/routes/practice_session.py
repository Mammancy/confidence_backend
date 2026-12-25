from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.schemas.practice_session import (
    PracticeSessionCreate,
    PracticeSessionFeedback,
    PracticeSessionListResponse,
    PracticeSessionResponse,
    PracticeSessionUpdate,
)
from app.schemas.partner_review import PartnerReviewCreate, PartnerReviewResponse
from app.schemas.practice_room import PracticeRoomMessagesResponse, PracticeRoomResponse
from app.services.partner_review_service import PartnerReviewService
from app.services.realtime_practice_service import PracticeRoomManager
from app.services.practice_room_service import PracticeRoomService
from app.services.practice_session_service import PracticeSessionService
from app.services.rate_limit_service import user_limit
from pydantic import BaseModel, Field
from app.models.practice_room import PracticeRoom
from sqlalchemy import select

router = APIRouter(prefix="/practice-sessions", tags=["practice-sessions"])


def _practice_value_error(exc: ValueError) -> HTTPException:
    detail = str(exc)
    status_code = 404 if "not found" in detail.lower() else 400
    return HTTPException(status_code=status_code, detail=detail)


@router.post("", response_model=PracticeSessionResponse)
async def create_practice_session(
    payload: PracticeSessionCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeSessionResponse:
    try:
        return PracticeSessionService(db).create(user=current_user, payload=payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("", response_model=PracticeSessionListResponse)
async def list_practice_sessions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeSessionListResponse:
    return PracticeSessionService(db).list(user_id=current_user.id)


@router.get("/inbox")
def practice_inbox(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    from sqlalchemy import func, or_
    from app.models.practice_room_message import PracticeRoomMessage
    from app.models.practice_session import PracticeSession

    latest = (select(PracticeRoomMessage.session_id, func.max(PracticeRoomMessage.id).label("message_id"))
              .join(PracticeSession, PracticeSession.id == PracticeRoomMessage.session_id)
              .where(or_(PracticeSession.requester_user_id == current_user.id,
                         PracticeSession.partner_user_id == current_user.id))
              .group_by(PracticeRoomMessage.session_id).subquery())
    rows = db.scalars(select(PracticeRoomMessage).join(latest, PracticeRoomMessage.id == latest.c.message_id)
                      .order_by(PracticeRoomMessage.created_at.desc(), PracticeRoomMessage.id.desc()).limit(50)).all()
    manager = PracticeRoomManager(db)
    items = []
    for message in rows:
        try:
            session = manager.authorize_session(session_id=message.session_id, user_id=current_user.id)
        except (PermissionError, ValueError):
            continue
        items.append({"session_id": session.id, "topic": session.topic, "content": message.content,
                      "created_at": message.created_at, "sender_user_id": message.sender_user_id})
    return {"items": items}


@router.post("/{session_id}/room", response_model=PracticeRoomResponse)
async def create_practice_room(
    session_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeRoomResponse:
    try:
        return PracticeRoomService(db).create_room(session_id=session_id, user_id=current_user.id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise _practice_value_error(exc) from exc


@router.get("/{session_id}/room", response_model=PracticeRoomResponse)
async def get_practice_room(
    session_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeRoomResponse:
    try:
        return PracticeRoomService(db).get_room(session_id=session_id, user_id=current_user.id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise _practice_value_error(exc) from exc


class PracticeMessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


@router.post("/{session_id}/messages", dependencies=[Depends(user_limit("practice-message", 60, 60))])
def send_practice_message(session_id: int, payload: PracticeMessageCreate,
                          current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    manager = PracticeRoomManager(db)
    try:
        manager.authorize_session(session_id=session_id, user_id=current_user.id)
        room = db.scalar(select(PracticeRoom).where(PracticeRoom.session_id == session_id))
        if room is None or room.status != "active":
            raise ValueError("Start the practice room before sending messages.")
        return manager.persist_message(room=room, sender=current_user, content=payload.content)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise _practice_value_error(exc) from exc


@router.get("/{session_id}/messages", response_model=PracticeRoomMessagesResponse)
async def get_practice_room_messages(
    session_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeRoomMessagesResponse:
    try:
        return PracticeRoomManager(db).list_messages(session_id=session_id, user_id=current_user.id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise _practice_value_error(exc) from exc


@router.post("/{session_id}/review", response_model=PartnerReviewResponse)
async def create_partner_review(
    session_id: int,
    payload: PartnerReviewCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PartnerReviewResponse:
    try:
        return PartnerReviewService(db).create_review(
            session_id=session_id,
            reviewer=current_user,
            payload=payload,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{session_id}/room/start", response_model=PracticeRoomResponse)
async def start_practice_room(
    session_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeRoomResponse:
    try:
        return PracticeRoomService(db).start_room(session_id=session_id, user_id=current_user.id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise _practice_value_error(exc) from exc


@router.post("/{session_id}/room/end", response_model=PracticeRoomResponse)
async def end_practice_room(
    session_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeRoomResponse:
    try:
        room = PracticeRoomService(db).end_room(session_id=session_id, user_id=current_user.id)
        PracticeSessionService(db).complete(
            session_id=session_id, user=current_user, payload=PracticeSessionFeedback()
        )
        return room
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise _practice_value_error(exc) from exc


@router.get("/{session_id}", response_model=PracticeSessionResponse)
async def get_practice_session(
    session_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeSessionResponse:
    try:
        return PracticeSessionService(db).get(session_id=session_id, user_id=current_user.id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise _practice_value_error(exc) from exc


@router.patch("/{session_id}", response_model=PracticeSessionResponse)
async def update_practice_session(
    session_id: int,
    payload: PracticeSessionUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeSessionResponse:
    try:
        return PracticeSessionService(db).update(session_id=session_id, user_id=current_user.id, payload=payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc



@router.patch("/{session_id}/complete", response_model=PracticeSessionResponse)
async def complete_practice_session(
    session_id: int,
    payload: PracticeSessionFeedback,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeSessionResponse:
    try:
        return PracticeSessionService(db).complete(session_id=session_id, user=current_user, payload=payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/{session_id}/cancel", response_model=PracticeSessionResponse)
async def cancel_practice_session(
    session_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeSessionResponse:
    try:
        return PracticeSessionService(db).cancel(session_id=session_id, user_id=current_user.id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
