"""Importing WhatsApp exports and managing a user's conversations. Owns every transaction.

The uploaded file is only held in memory while it is validated and parsed; it is never stored.
A newer export of a chat that is already stored continues that conversation: only its new messages
are added, and anything uncertain is asked first (app.domain.continuity decides). Every import
attempt leaves one row in the import history; rejected and failed attempts on a best-effort basis.

One user's imports and conversation deletions run one at a time (conversation_repository.lock_user),
so an import decides on, and writes to, data nothing else is changing.
"""

import logging
from collections import Counter
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, InvalidInputError, NotFoundError, PayloadTooLargeError
from app.domain import continuity
from app.domain.entities import DateOrder, Message, ParsedChat
from app.domain.imports import derive_title, fingerprint
from app.domain.parsing.whatsapp import parse_whatsapp_chat
from app.infrastructure import conversation_repository, database, import_repository
from app.infrastructure.models import Conversation, ConversationMessage, ImportBatch
from app.services import profile_service

logger = logging.getLogger(__name__)

MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_FILENAME_LENGTH = 255  # conversations.original_filename
NOT_FOUND = "Conversation not found."
ALREADY_IMPORTED = (
    "This chat has already been imported. To import it again (for example with a different "
    "date order), delete the existing conversation first."
)
NO_MESSAGES = (
    "No WhatsApp messages were found in this file. Upload the .txt file from "
    "WhatsApp's \"Export chat\" (Without media)."
)
FILE_CHANGED = "This is not the file that was checked. Check the file again."
SITUATION_CHANGED = "Your conversations changed while this import was being decided. Check the file again."

# The confirmation fields each action needs, exactly; an automatic import (no action) takes none.
ACTION_FIELDS: dict[str | None, tuple[str, ...]] = {
    None: (),
    "create_new": ("expected_file_hash", "expected_reason"),
    "append": ("expected_file_hash", "expected_reason", "conversation_id", "expected_new_count"),
    "append_including_identical": ("expected_file_hash", "expected_reason", "conversation_id", "expected_new_count"),
}


@dataclass(frozen=True, slots=True)
class ImportResult:
    status: str  # created, appended, unchanged or needs_confirmation
    reason: str | None  # why it was unchanged or needs confirmation; for a confirmed import, what was confirmed
    file_hash: str  # what a confirmation must send back as expected_file_hash
    chat: ParsedChat  # the parser's report: date order, ambiguity, skipped lines, warnings
    conversation: Conversation | None  # created, appended to or unchanged; or the one candidate
    counts: continuity.Counts
    examples: tuple[Message, ...] = ()  # needs_confirmation: identical-looking new messages
    choices: tuple[continuity.Choice, ...] = ()  # needs_confirmation: what the user may confirm


@dataclass(frozen=True, slots=True)
class ConversationOverview:
    conversation: Conversation
    participants: list[profile_service.ParticipantView]  # most messages first


@dataclass(frozen=True, slots=True)
class MessageSlice:
    total: int
    messages: list[ConversationMessage]


@dataclass(frozen=True, slots=True)
class HistoryPage:
    total: int
    items: list[tuple[ImportBatch, str | None]]  # each attempt with its conversation's title, newest first


def import_whatsapp_export(
    db: Session,
    *,
    user_id: int,
    filename: str | None,
    data: bytes,
    date_order: DateOrder | None = None,
    action: str | None = None,
    expected_file_hash: str | None = None,
    expected_reason: str | None = None,
    conversation_id: int | None = None,
    expected_new_count: int | None = None,
) -> ImportResult:
    """Validate and parse an uploaded export, then create, append, leave unchanged or ask.

    Without `action` the decision is applied as made. With one, the request confirms an earlier
    needs_confirmation answer: it sends that answer's file hash and reason, the date order the first
    request sent, and for an append the conversation and new-message count. It is applied only if a
    decision made now is still that confirmation and still offers that choice with that count;
    otherwise 409 and nothing is written. Only the server's own messages are ever written.
    """
    history: dict[str, Any] = {"user_id": user_id, "original_filename": _name_for_history(filename)}
    try:
        _check_fields(
            action,
            expected_file_hash=expected_file_hash,
            expected_reason=expected_reason,
            conversation_id=conversation_id,
            expected_new_count=expected_new_count,
        )
    except InvalidInputError:
        _record(db, history, "rejected", "invalid_request")
        raise
    try:
        filename = _validated_filename(filename)
        text = _decoded_text(data)
    except PayloadTooLargeError:
        _record(db, history, "rejected", "file_too_large")
        raise
    except InvalidInputError:
        _record(db, history, "rejected", "invalid_file")
        raise
    history["file_hash"] = fingerprint(text)
    if action is not None and history["file_hash"] != expected_file_hash:
        _record(db, history, "rejected", "file_changed")
        raise ConflictError(FILE_CHANGED)

    try:
        return _import(
            db,
            history,
            filename=filename,
            text=text,
            date_order=date_order,
            action=action,
            expected_reason=expected_reason,
            conversation_id=conversation_id,
            expected_new_count=expected_new_count,
        )
    except AppError:
        raise  # an expected answer, recorded where it was decided
    except Exception:
        _rollback(db)
        with Session(db.get_bind()) as apart:  # the request's session may be unusable now
            _record(apart, history, "failed", "error")
        raise


def _import(
    db: Session,
    history: dict[str, Any],
    *,
    filename: str,
    text: str,
    date_order: DateOrder | None,
    action: str | None,
    expected_reason: str | None,
    conversation_id: int | None,
    expected_new_count: int | None,
) -> ImportResult:
    user_id = history["user_id"]
    conversation_repository.lock_user(db, user_id)  # before reading anything the decision depends on
    if action is None:
        done = import_repository.find_completed(db, user_id, history["file_hash"])
        if done is not None:
            _record(db, history, "rejected", "already_imported", conversation_id=done.conversation_id)
            raise ConflictError(ALREADY_IMPORTED)
    elif conversation_id is not None and conversation_repository.get_conversation(db, user_id, conversation_id) is None:
        _record(db, history, "rejected", "conversation_not_found")  # never another user's conversation id
        raise NotFoundError(NOT_FOUND)

    chat = parse_whatsapp_chat(text, date_order)  # the decoded text itself, not the fingerprint's copy
    senders = Counter(message.sender for message in chat.messages if message.sender is not None)
    if not senders:
        _record(db, history, "rejected", "invalid_file")
        raise InvalidInputError(NO_MESSAGES)
    history["parsed_count"] = len(chat.messages)
    title = derive_title(filename, [name for name, _ in senders.most_common()])
    store = conversation_repository.UserConversations(db, user_id)
    decision = continuity.decide(chat, store, title=title, text=text, date_order=date_order)

    if action is not None:
        choice = decision.offered(action, conversation_id, expected_reason)
        if choice is None or (choice.action != "create_new" and len(choice.messages) != expected_new_count):
            target = conversation_id if conversation_id is not None else _id(decision.conversation)
            _record(db, history, "rejected", "situation_changed", conversation_id=target)
            raise ConflictError(SITUATION_CHANGED)
        if choice.action == "create_new":
            return _create(db, history, chat, title=title, filename=filename, reason=expected_reason)
        return _append(db, history, chat, choice.conversation, choice.messages, choice.counts, expected_reason)

    if decision.kind == "create":
        return _create(db, history, chat, title=title, filename=filename, reason=None)
    if decision.kind == "append":
        return _append(db, history, chat, decision.conversation, decision.messages, decision.counts, None)
    status = "unchanged" if decision.kind == "unchanged" else "needs_confirmation"
    _record(
        db, history, status, decision.reason,
        conversation_id=_id(decision.conversation), **_count_fields(decision.counts, added=0),
    )
    return ImportResult(
        status, decision.reason, history["file_hash"], chat, decision.conversation, decision.counts,
        decision.examples, decision.choices,
    )


def _create(
    db: Session, history: dict[str, Any], chat: ParsedChat, *, title: str, filename: str, reason: str | None
) -> ImportResult:
    try:
        conversation = conversation_repository.add_conversation(
            db,
            user_id=history["user_id"],
            title=title,
            original_filename=filename,
            content_hash=history["file_hash"],
            chat=chat,
        )
        import_repository.add_batch(
            db, **history, conversation_id=conversation.id, status="created", reason=reason,
            added_count=len(chat.messages), first_position=0,
        )
        db.refresh(conversation)  # imported_at, while still in this transaction
        _commit(db)
    except IntegrityError:
        db.rollback()
        # Only possible when a writer skips the user lock: the same file committed meanwhile.
        if conversation_repository.get_conversation_by_hash(db, history["user_id"], history["file_hash"]) is not None:
            _record(db, history, "rejected", "already_imported")
            raise ConflictError(ALREADY_IMPORTED) from None
        raise
    return ImportResult("created", reason, history["file_hash"], chat, conversation, continuity.Counts(len(chat.messages)))


def _append(
    db: Session,
    history: dict[str, Any],
    chat: ParsedChat,
    conversation: Conversation,
    messages: tuple[Message, ...],
    counts: continuity.Counts,
    reason: str | None,
) -> ImportResult:
    history["conversation_id"] = conversation.id  # also for a failure record
    first_position = conversation.message_count
    if not conversation_repository.append_messages(db, conversation, messages):
        db.rollback()  # the guarded UPDATE found another count: nothing was written
        _record(db, history, "rejected", "situation_changed")
        raise ConflictError(SITUATION_CHANGED)
    import_repository.add_batch(
        db, **history, status="appended", reason=reason, first_position=first_position,
        **_count_fields(counts, added=len(messages)),
    )
    db.refresh(conversation)
    _commit(db)
    return ImportResult("appended", reason, history["file_hash"], chat, conversation, counts)


def list_conversations(db: Session, user_id: int) -> list[Conversation]:
    """The user's conversations, newest import first. An empty list is a normal answer."""
    return conversation_repository.list_conversations(db, user_id)


def get_conversation_detail(db: Session, user_id: int, conversation_id: int) -> ConversationOverview:
    """The conversation and its participants, whose records are created here the first time."""
    conversation = _owned_conversation(db, user_id, conversation_id)
    participants = profile_service.list_participants(db, user_id, conversation)
    return ConversationOverview(conversation=conversation, participants=participants)


def get_message_page(
    db: Session, user_id: int, conversation_id: int, *, offset: int, limit: int
) -> MessageSlice:
    """Messages in export order. A page past the end is empty; the conversation must be the user's."""
    conversation = _owned_conversation(db, user_id, conversation_id)
    messages = conversation_repository.get_messages(
        db, user_id, conversation_id, offset=offset, limit=limit
    )
    return MessageSlice(total=conversation.message_count, messages=messages)


def delete_conversation(db: Session, user_id: int, conversation_id: int) -> None:
    """Delete a conversation with its messages and import history. Waits for a running import."""
    conversation_repository.lock_user(db, user_id)
    if not conversation_repository.delete_conversation(db, user_id, conversation_id):
        raise NotFoundError(NOT_FOUND)
    database.commit(db)


def list_import_history(db: Session, user_id: int, *, offset: int, limit: int) -> HistoryPage:
    """The user's import attempts, newest first. An empty page is a normal answer."""
    return HistoryPage(
        total=import_repository.count_batches(db, user_id),
        items=import_repository.list_batches(db, user_id, offset=offset, limit=limit),
    )


def _owned_conversation(db: Session, user_id: int, conversation_id: int) -> Conversation:
    conversation = conversation_repository.get_conversation(db, user_id, conversation_id)
    if conversation is None:
        raise NotFoundError(NOT_FOUND)  # also for another user's conversation: existence is not revealed
    return conversation


# ---------- validation ----------

def _check_fields(action: str | None, **fields: object) -> None:
    """An automatic request sends no confirmation fields; each action sends exactly its own."""
    if action not in ACTION_FIELDS:
        raise InvalidInputError(f"Unknown action: {action}.")
    given = {name for name, value in fields.items() if value is not None}
    needed = set(ACTION_FIELDS[action])
    if given == needed:
        return
    if action is None:
        raise InvalidInputError(f"Only a confirmation (with an action) may send {', '.join(sorted(given))}.")
    raise InvalidInputError(f"The action {action} needs exactly these fields: {', '.join(sorted(needed))}.")


def _validated_filename(filename: str | None) -> str:
    name = _usable_name(filename)
    if not name.lower().endswith(".txt"):
        raise InvalidInputError("Upload the exported .txt file (WhatsApp, Export chat, Without media).")
    return name


def _usable_name(filename: str | None) -> str:
    name = PureWindowsPath(filename or "").name  # some browsers send a full path; keep the last part
    if not name or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise InvalidInputError("The upload has no valid file name.")
    if len(name) > MAX_FILENAME_LENGTH:
        raise InvalidInputError(
            f"The file name is longer than {MAX_FILENAME_LENGTH} characters. Rename the file and try again."
        )
    return name


def _name_for_history(filename: str | None) -> str | None:
    """The file name as the history shows it; None when it is not a usable name."""
    try:
        return _usable_name(filename)
    except InvalidInputError:
        return None


def _decoded_text(data: bytes) -> str:
    """The upload as text. Its content decides; the file name and Content-Type are not trusted."""
    if len(data) > MAX_IMPORT_BYTES:
        raise PayloadTooLargeError("The file is larger than 5 MB.")
    if not data:
        raise InvalidInputError("The file is empty.")
    try:
        text = data.decode("utf-8-sig")  # UTF-8, with or without a BOM
    except UnicodeDecodeError:
        raise InvalidInputError(
            "The file is not UTF-8 text. Export the chat again from WhatsApp (Without media) "
            "and upload the .txt file."
        ) from None
    if "\x00" in text:  # binary data; PostgreSQL text cannot store it either
        raise InvalidInputError("The file contains binary data, not a text chat export.")
    return text


# ---------- history and transactions ----------

def _record(db: Session, history: dict[str, Any], status: str, reason: str | None, **fields: Any) -> None:
    """Add one history row and commit it, best effort: a failure is logged, never raised, so it
    cannot replace the answer. If its conversation was deleted meanwhile, the row is kept without it."""
    row = history | {"status": status, "reason": reason} | fields
    try:
        try:
            import_repository.add_batch(db, **row)
            _commit(db)
        except IntegrityError:
            if row.get("conversation_id") is None:
                raise
            db.rollback()
            import_repository.add_batch(db, **(row | {"conversation_id": None}))
            _commit(db)
    except Exception:
        logger.exception("Could not record an import attempt in the import history.")
        _rollback(db)


def _count_fields(counts: continuity.Counts, *, added: int) -> dict[str, int | None]:
    return {"added_count": added, "skipped_count": counts.skipped, "changed_count": counts.changed_in_history}


def _commit(db: Session) -> None:
    """Commit without expiring what was loaded: the answer is built from it after the commit, and a
    deletion committed right after must not turn a finished import into an error."""
    db.expire_on_commit = False
    try:
        database.commit(db)  # 409 (nothing written) when SQLite's lock stays busy
    finally:
        db.expire_on_commit = True


def _rollback(db: Session) -> None:
    try:
        db.rollback()
    except Exception:  # e.g. the connection is gone; the original error is what matters
        logger.warning("Rollback after a failed import did not work either.", exc_info=True)


def _id(conversation: Conversation | None) -> int | None:
    return None if conversation is None else conversation.id
