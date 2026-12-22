"""Account erasure and optional learning-memory controls."""
from pathlib import Path

from sqlalchemy import case, inspect, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import Base, User
from app.models.memory import Memory
from app.models.memory_summary import MemorySummary
from app.models.privacy_audio_deletion import PrivacyAudioDeletion
from app.services import audio_storage


class PrivacyDeletionError(RuntimeError):
    """Erasure could not be completed safely."""


def clear_learning_memories(db: Session, user_id: int) -> None:
    db.execute(select(User.id).where(User.id == user_id).with_for_update())
    db.execute(Memory.__table__.delete().where(Memory.user_id == user_id))
    db.execute(MemorySummary.__table__.delete().where(MemorySummary.user_id == user_id))


def owned_audio_filenames(user_id: int) -> set[str]:
    names = set()
    for directory in (audio_storage.PRIVATE_DIR, audio_storage.LEGACY_DIR):
        if not directory.exists():
            continue
        for path in directory.iterdir():
            match = audio_storage._NAME.fullmatch(path.name)
            if match and int(match.group(1)) == user_id:
                names.add(path.name)
    return names


def retry_audio_deletions(db: Session, filenames: set[str] | None = None, limit: int = 100) -> int:
    """Retry durable cleanup jobs. Return the number still pending in this batch."""
    query = select(PrivacyAudioDeletion.filename).order_by(PrivacyAudioDeletion.created_at).limit(limit)
    if filenames is not None:
        if not filenames:
            return 0
        query = select(PrivacyAudioDeletion.filename).where(PrivacyAudioDeletion.filename.in_(filenames))
    pending = 0
    for filename in db.scalars(query).all():
        if not audio_storage._NAME.fullmatch(filename):
            pending += 1
            continue
        try:
            for directory in (audio_storage.PRIVATE_DIR, audio_storage.LEGACY_DIR):
                path = directory / filename
                if path.is_symlink() or path.resolve().parent != directory.resolve():
                    raise OSError("Unsafe audio path")
                path.unlink(missing_ok=True)
        except OSError:
            pending += 1
            continue
        db.execute(PrivacyAudioDeletion.__table__.delete().where(PrivacyAudioDeletion.filename == filename))
    db.commit()
    return pending


def erase_account(db: Session, user_id: int) -> int:
    """Delete the account and dependent records atomically, then retry audio cleanup."""
    try:
        users = User.__table__
        if db.scalar(select(users.c.id).where(users.c.id == user_id).with_for_update()) is None:
            raise PrivacyDeletionError("Account not found.")
        tables = list(Base.metadata.sorted_tables)
        affected = {users: select(users.c.id).where(users.c.id == user_id)}
        predicates = {}
        audit = Base.metadata.tables["admin_audit_logs"]
        for table in tables:
            if table is users or table is audit:
                continue
            conditions = [
                fk.parent.in_(affected[fk.column.table])
                for fk in table.foreign_keys if fk.column.table in affected
            ]
            if not conditions:
                continue
            keys = list(table.primary_key.columns)
            if len(keys) != 1:
                raise PrivacyDeletionError("Unsupported account data relationship.")
            predicate = or_(*conditions)
            affected[table] = select(keys[0]).where(predicate)
            predicates[table] = predicate

        # Refuse to leave behind unrecognized dependent tables.
        inspector = inspect(db.connection())
        known = set(Base.metadata.tables)
        legacy = {"message_emotional_tags", "emotional_memories"}
        affected_names = {table.name for table in affected}
        for name in inspector.get_table_names():
            if name in known or name in legacy:
                continue
            if any(fk.get("referred_table") in affected_names for fk in inspector.get_foreign_keys(name)):
                raise PrivacyDeletionError("Unrecognized account data relationship.")

        names = owned_audio_filenames(user_id)
        for name in names:
            if db.get(PrivacyAudioDeletion, name) is None:
                db.add(PrivacyAudioDeletion(filename=name))
        db.flush()

        # Retain audit events with identifying fields removed.
        a = audit.c
        target = (a.target_type == "user") & (a.target_id == user_id)
        actor = a.admin_user_id == user_id
        db.execute(audit.update().where(or_(actor, target)).values(
            admin_user_id=case((actor, None), else_=a.admin_user_id),
            target_id=case((target, None), else_=a.target_id),
            ip_address=None, user_agent=None, detail=None, metadata_json=None,
        ))

        if legacy.intersection(inspector.get_table_names()):
            from app.models.conversation import Conversation
            from app.models.message import Message
            from app.services.admin_user_service import AdminUserService
            conversation_ids = list(db.scalars(select(Conversation.id).where(Conversation.user_id == user_id)))
            message_ids = list(db.scalars(select(Message.id).where(or_(
                Message.user_id == user_id, Message.conversation_id.in_(conversation_ids)
            ))))
            AdminUserService(db)._delete_optional_emotional_rows(
                user_id=user_id, conversation_ids=conversation_ids, message_ids=message_ids
            )

        for table in reversed(tables):
            if table in predicates:
                db.execute(table.delete().where(predicates[table]))
        db.execute(users.delete().where(users.c.id == user_id))
        db.commit()
    except (SQLAlchemyError, OSError, PrivacyDeletionError) as exc:
        db.rollback()
        raise PrivacyDeletionError("Account erasure could not be completed safely.") from exc

    # The database commit is final. Keep jobs for retry if storage is unavailable.
    try:
        return retry_audio_deletions(db, names)
    except SQLAlchemyError:
        db.rollback()
        return len(names)
