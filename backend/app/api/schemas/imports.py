from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel

from app.api.schemas.conversations import ConversationRef
from app.services.conversation_service import HistoryPage

ImportRecordStatus = Literal["created", "appended", "unchanged", "needs_confirmation", "rejected", "failed"]


class ImportRecord(BaseModel):
    """One import attempt. The uploaded file is never stored, and no message text is shown here."""

    id: int
    created_at: datetime  # a real instant
    original_filename: str | None  # None when the upload had no usable file name
    conversation: ConversationRef | None  # None when no single conversation was involved
    status: ImportRecordStatus
    # e.g. identical_looking (see ImportReason), or why it was rejected: invalid_request,
    # invalid_file, file_too_large, file_changed, already_imported, conversation_not_found,
    # situation_changed; "error" for a failure
    reason: str | None
    parsed_count: int | None  # messages in the export; None when it was not read
    added_count: int | None  # messages written
    skipped_count: int | None  # identical-looking messages left out
    changed_count: int | None  # matched messages whose text differed; the stored text was kept


class ImportHistoryPage(BaseModel):
    items: list[ImportRecord]  # newest first
    total: int
    offset: int
    limit: int

    @classmethod
    def from_page(cls, page: HistoryPage, *, offset: int, limit: int) -> Self:
        return cls(
            items=[
                ImportRecord(
                    id=batch.id,
                    created_at=batch.created_at,
                    original_filename=batch.original_filename,
                    conversation=None if title is None else ConversationRef(id=batch.conversation_id, title=title),
                    status=batch.status,
                    reason=batch.reason,
                    parsed_count=batch.parsed_count,
                    added_count=batch.added_count,
                    skipped_count=batch.skipped_count,
                    changed_count=batch.changed_count,
                )
                for batch, title in page.items
            ],
            total=page.total,
            offset=offset,
            limit=limit,
        )
