from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict

from app.domain.continuity import Action, Choice
from app.domain.entities import DateOrder
from app.services.conversation_service import ConversationOverview, ImportResult, MessageSlice

ImportStatus = Literal["created", "appended", "unchanged", "needs_confirmation"]
# Why an import was unchanged or needs confirmation; a confirmed import repeats the reason it confirmed.
ImportReason = Literal[
    "no_new_messages",  # unchanged: the export ends where the conversation ends
    "older_export",  # unchanged: the export ends inside the conversation's history
    "identical_looking",  # new messages look exactly like stored ones; they are skipped unless included
    "one_sided",  # the matching messages have only one sender, which is too weak to be sure
    "ambiguous_position",  # the conversation's last messages appear more than once in the export
    "multiple_conversations",  # more than one conversation matches; the user picks one
    "history_differs",  # matched with some edited or deleted messages; the stored versions are kept
    "no_safe_boundary",  # something matches, but not well enough to know where new messages start
    "date_order_differs",  # matches only when the dates are read like the conversation reads them
    "possible_match",  # same name and people, but no messages in common to continue from
]


class ConversationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    source: str
    original_filename: str
    message_count: int
    first_message_at: datetime  # clock time as exported, no time zone
    last_message_at: datetime
    date_order: DateOrder
    date_order_ambiguous: bool
    imported_at: datetime


class Participant(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int | None  # null: no profile and cannot be "You are"; the name is over 2,000 bytes, treated as malformed
    name: str
    message_count: int
    is_self: bool  # the participant saved as "You are"; at most one per conversation


class ConversationDetail(ConversationSummary):
    participants: list[Participant]  # most messages first; system messages are not counted

    @classmethod
    def from_overview(cls, overview: ConversationOverview) -> Self:
        summary = ConversationSummary.model_validate(overview.conversation)
        return cls(
            **summary.model_dump(),
            participants=[Participant.model_validate(participant) for participant in overview.participants],
        )


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    position: int  # 0-based export order
    sent_at: datetime  # clock time as exported, no time zone
    sender: str | None  # None for a system message
    content: str


class MessagePage(BaseModel):
    items: list[MessageResponse]
    total: int
    offset: int
    limit: int

    @classmethod
    def from_slice(cls, page: MessageSlice, *, offset: int, limit: int) -> Self:
        return cls(
            items=[MessageResponse.model_validate(message) for message in page.messages],
            total=page.total,
            offset=offset,
            limit=limit,
        )


class ConversationRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str


class ImportCounts(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    parsed: int  # messages in the export
    already_imported: int | None  # export messages up to the end of the part already stored
    changed_in_history: int | None  # stored messages whose text differs in the export; stored text kept
    safe: int | None  # new messages added (appended) or that "append" would add
    skipped: int | None  # new messages that look identical to stored ones, left out


class MessagePreview(BaseModel):
    sent_at: datetime  # clock time as exported, no time zone
    sender: str | None
    content: str


class ImportChoice(BaseModel):
    action: Action
    conversation: ConversationRef | None  # what an append adds to; None for create_new
    date_order: DateOrder | None  # how the added messages' dates are read (shown only, never sent back)
    new_count: int | None  # append actions: messages it adds; send it back as expected_new_count
    skipped_count: int | None  # identical-looking messages it leaves out

    @classmethod
    def from_choice(cls, choice: Choice) -> Self:
        appends = choice.action != "create_new"
        return cls(
            action=choice.action,
            conversation=None if choice.conversation is None else ConversationRef.model_validate(choice.conversation),
            date_order=choice.date_order,
            new_count=len(choice.messages) if appends else None,
            skipped_count=choice.counts.skipped if appends and choice.counts else None,
        )


class ImportResponse(BaseModel):
    status: ImportStatus
    reason: ImportReason | None
    file_hash: str  # needs_confirmation: send it back as expected_file_hash
    conversation: ConversationSummary | None  # created, appended to, unchanged, or the one candidate
    counts: ImportCounts
    identical_examples: list[MessagePreview]  # at most 5
    choices: list[ImportChoice]  # needs_confirmation only; cancelling is up to the client
    detected_date_order: DateOrder
    date_order_ambiguous: bool
    skipped_line_count: int
    warnings: list[str]

    @classmethod
    def from_result(cls, result: ImportResult) -> Self:
        conversation = result.conversation
        return cls(
            status=result.status,
            reason=result.reason,
            file_hash=result.file_hash,
            conversation=None if conversation is None else ConversationSummary.model_validate(conversation),
            counts=ImportCounts.model_validate(result.counts),
            identical_examples=[
                MessagePreview(sent_at=m.timestamp, sender=m.sender, content=m.content) for m in result.examples
            ],
            choices=[ImportChoice.from_choice(choice) for choice in result.choices],
            detected_date_order=result.chat.detected_date_order,
            date_order_ambiguous=result.chat.date_order_ambiguous,
            skipped_line_count=result.chat.skipped_line_count,
            warnings=list(result.chat.warnings),
        )
