from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.community_safety import CommunityBlock


def blocked_ids(db: Session, user_id: int) -> set[int]:
    rows = db.execute(select(CommunityBlock.blocker_id, CommunityBlock.blocked_id).where(
        or_(CommunityBlock.blocker_id == user_id, CommunityBlock.blocked_id == user_id)))
    return {blocked if blocker == user_id else blocker for blocker, blocked in rows}


def require_community_contact(db: Session, first: int, second: int) -> None:
    if second in blocked_ids(db, first):
        raise PermissionError("This practice contact is unavailable.")
