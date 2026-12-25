"""Private chat revisions and moderated community discussions."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.admin_auth import get_admin_user, require_admin_csrf
from app.dependencies.auth import get_current_user
from app.models.conversation import Conversation
from app.models.learning_journey import ChatRevision, CommunityPost, SupportTicket
from app.models.message import Message
from app.models.user import User
from app.services.community_safety_service import blocked_ids
from app.services.admin_audit_service import AdminAuditService
from app.services.rate_limit_service import user_limit

router = APIRouter(tags=["learning-journey"])


class RevisionCreate(BaseModel):
    message_id: int = Field(ge=1)
    alternative: str = Field(min_length=1, max_length=2000)


class PostCreate(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    body: str = Field(min_length=10, max_length=3000)


class Review(BaseModel):
    status: str = Field(pattern="^(approved|rejected)$")


class TicketCreate(BaseModel):
    subject: str = Field(min_length=2, max_length=120)
    message: str = Field(min_length=10, max_length=3000)


class TicketResolve(BaseModel):
    response: str = Field(min_length=2, max_length=1500)


@router.get("/chat/rewind/messages")
def rewind_messages(limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    query = select(Message).join(Conversation, Message.conversation_id == Conversation.id).where(
        Conversation.user_id == user.id, Message.role == "user")
    rows = db.scalars(query.order_by(Message.id.desc()).offset(offset).limit(limit + 1)).all()
    return {"items": [{"id": m.id, "content": m.content, "created_at": m.created_at}
                      for m in rows[:limit]], "has_more": len(rows) > limit}


@router.get("/chat/rewind/messages/{message_id}")
def rewind_message(message_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    message = db.scalar(select(Message).join(Conversation).where(
        Message.id == message_id, Conversation.user_id == user.id, Message.role == "user"))
    if message is None:
        raise HTTPException(404, "Message not found.")
    revisions = db.scalars(select(ChatRevision).where(ChatRevision.message_id == message_id,
                           ChatRevision.user_id == user.id).order_by(ChatRevision.id.desc())).all()
    return {"id": message.id, "content": message.content, "revisions": [
        {"id": r.id, "alternative": r.alternative, "created_at": r.created_at} for r in revisions]}


@router.post("/chat/rewind/revisions", dependencies=[Depends(user_limit("chat-revision", 60, 3600))])
def save_revision(payload: RevisionCreate, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)) -> dict:
    message = db.scalar(select(Message).join(Conversation).where(
        Message.id == payload.message_id, Conversation.user_id == user.id, Message.role == "user"))
    if message is None:
        raise HTTPException(404, "Message not found.")
    alternative = payload.alternative.strip()
    if not alternative:
        raise HTTPException(422, "Enter an alternative response.")
    revision = ChatRevision(user_id=user.id, message_id=message.id, alternative=alternative)
    db.add(revision)
    db.commit()
    return {"success": True, "id": revision.id}


@router.delete("/chat/rewind/revisions/{revision_id}")
def delete_revision(revision_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    revision = db.scalar(select(ChatRevision).where(ChatRevision.id == revision_id, ChatRevision.user_id == user.id))
    if revision is None:
        raise HTTPException(404, "Revision not found.")
    db.delete(revision)
    db.commit()
    return {"success": True}


@router.get("/community/discussions")
def discussions(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    hidden = blocked_ids(db, user.id)
    rows = db.execute(select(CommunityPost, User).join(User, CommunityPost.user_id == User.id).where(
        (CommunityPost.user_id == user.id) | ((CommunityPost.status == "approved") &
        User.is_active.is_(True) & User.public_profile_visible.is_(True) & CommunityPost.user_id.not_in(hidden))
    ).order_by(CommunityPost.id.desc()).limit(100)).all()
    return {"items": [{"id": p.id, "user_id": p.user_id, "title": p.title, "body": p.body,
                       "status": p.status, "display_name": u.full_name or "Learner",
                       "created_at": p.created_at} for p, u in rows]}


@router.post("/community/discussions", dependencies=[Depends(user_limit("community-discussion", 10, 3600))])
def create_discussion(payload: PostCreate, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)) -> dict:
    if not user.public_profile_visible:
        raise HTTPException(403, "Enable your community profile to post a discussion.")
    title, body = payload.title.strip(), payload.body.strip()
    if len(title) < 2 or len(body) < 10:
        raise HTTPException(422, "Enter a title and at least 10 characters of discussion.")
    post = CommunityPost(user_id=user.id, title=title, body=body, status="pending")
    db.add(post)
    db.commit()
    return {"success": True, "id": post.id, "status": post.status}


@router.delete("/community/discussions/{post_id}")
def delete_discussion(post_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    post = db.scalar(select(CommunityPost).where(CommunityPost.id == post_id, CommunityPost.user_id == user.id))
    if post is None:
        raise HTTPException(404, "Discussion not found.")
    db.delete(post)
    db.commit()
    return {"success": True}


@router.patch("/admin/discussions/{post_id}", dependencies=[Depends(require_admin_csrf)])
def review_discussion(post_id: int, payload: Review, request: Request, admin: User = Depends(get_admin_user),
                      db: Session = Depends(get_db)) -> dict:
    post = db.get(CommunityPost, post_id)
    if post is None:
        raise HTTPException(404, "Discussion not found.")
    post.status = payload.status
    db.commit()
    AdminAuditService(db).log(admin_user=admin, action="community_discussion_reviewed", request=request,
                              target_type="community_post", target_id=post_id, metadata={"status": payload.status})
    return {"success": True}


@router.get("/support/tickets")
def list_tickets(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(SupportTicket).where(SupportTicket.user_id == user.id)
                      .order_by(SupportTicket.id.desc()).limit(50))
    return {"items": [{"id": t.id, "subject": t.subject, "message": t.message, "status": t.status,
                       "response": t.response, "created_at": t.created_at} for t in rows]}


@router.post("/support/tickets", dependencies=[Depends(user_limit("support-ticket", 5, 3600))])
def create_ticket(payload: TicketCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    subject, message = payload.subject.strip(), payload.message.strip()
    if len(subject) < 2 or len(message) < 10:
        raise HTTPException(422, "Enter a subject and describe the problem.")
    ticket = SupportTicket(user_id=user.id, subject=subject, message=message, status="open", response="")
    db.add(ticket)
    db.commit()
    return {"success": True, "id": ticket.id}


@router.patch("/admin/support/tickets/{ticket_id}", dependencies=[Depends(require_admin_csrf)])
def resolve_ticket(ticket_id: int, payload: TicketResolve, request: Request,
                   admin: User = Depends(get_admin_user), db: Session = Depends(get_db)) -> dict:
    ticket = db.get(SupportTicket, ticket_id)
    if ticket is None:
        raise HTTPException(404, "Ticket not found.")
    response = payload.response.strip()
    if len(response) < 2:
        raise HTTPException(422, "Enter a response.")
    ticket.response, ticket.status = response, "resolved"
    db.commit()
    AdminAuditService(db).log(admin_user=admin, action="support_ticket_resolved", request=request,
                              target_type="support_ticket", target_id=ticket_id)
    return {"success": True}
