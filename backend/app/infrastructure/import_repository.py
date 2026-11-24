"""Import history (import_batches). Queries are scoped to one user; nothing here commits."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.infrastructure.models import Conversation, ImportBatch

# An earlier import with one of these statuses makes the same file count as already imported.
# needs_confirmation, rejected and failed never block a retry or a confirmation.
COMPLETED = ("created", "appended", "unchanged")


def add_batch(db: Session, **fields) -> ImportBatch:
    """Add one history row; `fields` are ImportBatch columns."""
    batch = ImportBatch(**fields)
    db.add(batch)
    return batch


def find_completed(db: Session, user_id: int, file_hash: str) -> ImportBatch | None:
    """The user's first created, appended or unchanged import of this file, if there is one."""
    return db.scalars(
        select(ImportBatch)
        .where(
            ImportBatch.user_id == user_id,
            ImportBatch.file_hash == file_hash,
            ImportBatch.status.in_(COMPLETED),
        )
        .order_by(ImportBatch.id)
        .limit(1)
    ).first()


def list_batches(db: Session, user_id: int, *, offset: int, limit: int) -> list[tuple[ImportBatch, str | None]]:
    """The user's import attempts, newest first, each with its conversation's title (None without one)."""
    rows = db.execute(
        select(ImportBatch, Conversation.title)
        .outerjoin(
            Conversation,
            (Conversation.id == ImportBatch.conversation_id) & (Conversation.user_id == ImportBatch.user_id),
        )
        .where(ImportBatch.user_id == user_id)
        .order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return [(batch, title) for batch, title in rows]


def count_batches(db: Session, user_id: int) -> int:
    return db.scalar(select(func.count()).select_from(ImportBatch).where(ImportBatch.user_id == user_id))
