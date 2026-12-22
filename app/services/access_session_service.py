"""Validate signed access tokens against current server-side session state."""
import anyio
from datetime import datetime, timezone
from fastapi import WebSocket
from app.models.user import User
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.models.auth_session import AuthSession
from app.services.token_service import TokenError, TokenService


def active_session(db: Session, session_id: str, user_id: int) -> AuthSession:
    if not isinstance(session_id, str) or not session_id or len(session_id) > 64:
        raise TokenError("Session is missing.")
    session = db.scalar(select(AuthSession).where(
        AuthSession.id == session_id, AuthSession.user_id == user_id,
        AuthSession.revoked_at.is_(None), AuthSession.expires_at > datetime.now(timezone.utc),
    ).execution_options(populate_existing=True))
    if session is None:
        raise TokenError("Session is no longer active.")
    return session


def resolve_access_user_id(token: str, db: Session) -> int:
    claims = TokenService.decode_access_claims(token)
    user_id = int(claims["sub"])
    active_session(db, claims.get("sid"), user_id)
    return user_id


async def receive_authorized_text(websocket: WebSocket, token: str, db: Session) -> str:
    """Recheck idle sockets periodically and before processing each incoming message."""
    while True:
        text = None
        with anyio.move_on_after(10):
            text = await websocket.receive_text()
        user_id = resolve_access_user_id(token, db)
        user = db.get(User, user_id, populate_existing=True)
        if user is None or not user.is_active:
            raise TokenError("Account inactive.")
        if text is not None:
            return text
