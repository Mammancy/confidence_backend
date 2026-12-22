"""Moderated, asynchronous text debates. Entries remain private until approved."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.admin_auth import get_admin_user, require_admin_csrf
from app.dependencies.auth import get_current_user
from app.models.arena import ArenaEntry, ArenaVote
from app.models.user import User
from app.services.admin_audit_service import AdminAuditService
from app.services.community_safety_service import blocked_ids
from app.services.rate_limit_service import user_limit

router = APIRouter(prefix="/arena", tags=["arena"])
admin_router = APIRouter(prefix="/admin/arena", tags=["admin-arena"])
PROMPTS = {
    "remote": "Is remote work better for team collaboration?",
    "reading": "Does daily reading improve communication?",
    "meetings": "Should teams use shorter meetings?",
}


class EntryCreate(BaseModel):
    prompt_key: str = Field(max_length=64)
    side: Literal["for", "against"]
    text: str = Field(min_length=10, max_length=2000)


class Review(BaseModel):
    status: Literal["approved", "rejected"]


def entry_view(entry: ArenaEntry, user: User | None = None) -> dict:
    return {"id": entry.id, "prompt_key": entry.prompt_key, "side": entry.side, "text": entry.text,
            "status": entry.status, "user_id": entry.user_id,
            "display_name": (user.full_name or f"Learner {user.id}") if user else "Your entry",
            "created_at": entry.created_at}


@router.get("/")
def list_arena(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    hidden = blocked_ids(db, user.id)
    rows = db.execute(select(ArenaEntry, User).join(User, User.id == ArenaEntry.user_id).where(
        (ArenaEntry.user_id == user.id) |
        ((ArenaEntry.status == "approved") & User.is_active.is_(True) & User.public_profile_visible.is_(True)
         & ArenaEntry.user_id.not_in(hidden))
    ).order_by(ArenaEntry.id.desc()).limit(100)).all()
    counts = dict(db.execute(select(ArenaVote.entry_id, func.count(ArenaVote.id)).group_by(ArenaVote.entry_id)).all())
    votes = dict(db.execute(select(ArenaVote.prompt_key, ArenaVote.entry_id).where(ArenaVote.user_id == user.id)).all())
    entries = []
    for entry, author in rows:
        item = entry_view(entry, author)
        item["votes"] = counts.get(entry.id, 0)
        item["my_vote"] = votes.get(entry.prompt_key) == entry.id
        entries.append(item)
    return {"prompts": [{"key": key, "title": title} for key, title in PROMPTS.items()], "entries": entries}


@router.post("/entries", dependencies=[Depends(user_limit("arena-entry", 10, 3600))])
def submit_entry(payload: EntryCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    if not user.public_profile_visible:
        raise HTTPException(status_code=403, detail="Enable public profile visibility to submit an entry.")
    text = payload.text.strip()
    if payload.prompt_key not in PROMPTS or len(text) < 10:
        raise HTTPException(status_code=422, detail="Choose a prompt and enter a response.")
    entry = ArenaEntry(user_id=user.id, prompt_key=payload.prompt_key, side=payload.side, text=text, status="pending")
    db.add(entry)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="You already have an entry for this debate.")
    return entry_view(entry, user)


@router.post("/entries/{entry_id}/vote", dependencies=[Depends(user_limit("arena-vote", 30, 3600))])
def vote(entry_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    entry = db.get(ArenaEntry, entry_id)
    if entry is None or entry.status != "approved" or entry.user_id == user.id or entry.user_id in blocked_ids(db, user.id):
        raise HTTPException(status_code=404, detail="Entry not available.")
    author = db.get(User, entry.user_id)
    if author is None or not author.is_active or not author.public_profile_visible:
        raise HTTPException(status_code=404, detail="Entry not available.")
    db.add(ArenaVote(user_id=user.id, entry_id=entry.id, prompt_key=entry.prompt_key))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="You already voted in this debate.")
    return {"success": True}


@router.delete("/entries/{entry_id}")
def withdraw(entry_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    entry = db.get(ArenaEntry, entry_id)
    if entry is None or entry.user_id != user.id:
        raise HTTPException(status_code=404, detail="Entry not found.")
    db.execute(delete(ArenaVote).where(ArenaVote.entry_id == entry.id))
    db.delete(entry)
    db.commit()
    return {"success": True}


@admin_router.get("/pending")
def pending(admin: User = Depends(get_admin_user), db: Session = Depends(get_db)) -> dict:
    entries = db.scalars(select(ArenaEntry).where(ArenaEntry.status == "pending")
                         .order_by(ArenaEntry.id).limit(100))
    return {"entries": [entry_view(entry) for entry in entries]}


@admin_router.patch("/entries/{entry_id}")
def review(entry_id: int, payload: Review, request: Request, admin: User = Depends(get_admin_user),
           csrf: None = Depends(require_admin_csrf), db: Session = Depends(get_db)) -> dict:
    entry = db.get(ArenaEntry, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found.")
    entry.status = payload.status
    if payload.status == "rejected":
        db.execute(delete(ArenaVote).where(ArenaVote.entry_id == entry.id))
    db.commit()
    AdminAuditService(db).log(admin_user=admin, action="arena_entry_reviewed", request=request,
                              target_type="arena_entry", target_id=entry_id, metadata={"status": payload.status})
    return {"success": True}
