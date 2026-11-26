"""Queries for conversations and their messages.

Every query is scoped to the owning user, so another user's conversation looks exactly like a
missing one (None, [] or False). Nothing here commits: the caller owns the transaction and rolls
back after an error.
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.domain.entities import Message, ParsedChat
from app.infrastructure import database
from app.infrastructure.models import Conversation, ConversationMessage, User


def lock_user(db: Session, user_id: int) -> None:
    """Serialise this user's writes (imports, deletions, profile changes) until the transaction ends.

    Call it before reading anything the write depends on. Another writer for the same user waits
    here, then reads everything this one committed.
    - PostgreSQL: SELECT ... FOR UPDATE on the user's row.
    - SQLite (tests only) ignores FOR UPDATE, so the transaction starts with BEGIN IMMEDIATE instead:
      SQLite's one write lock for the whole file. ConflictError (409) when it stays taken for the
      whole busy timeout; nothing was written by then.
    """
    connection = db.connection()
    # pysqlite opens a transaction only for a write, so an open one already holds the write lock. The
    # in-memory test database also shares one connection between sessions, where a second BEGIN fails.
    if connection.dialect.name == "sqlite" and not connection.connection.dbapi_connection.in_transaction:
        try:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        except OperationalError as error:
            if database.is_busy(error):
                raise ConflictError(database.BUSY) from None
            raise
    db.execute(select(User.id).where(User.id == user_id).with_for_update())


def add_conversation(
    db: Session,
    *,
    user_id: int,
    title: str,
    original_filename: str,
    content_hash: str,
    chat: ParsedChat,
) -> Conversation:
    """Insert a conversation and all its messages, keeping the export order as `position`.

    Raises ValueError for a chat without messages, and IntegrityError (at the flush) when this
    user already has a conversation with the same content_hash.
    """
    if not chat.messages:
        raise ValueError("A conversation needs at least one message.")

    sent_times = [message.timestamp for message in chat.messages]
    conversation = Conversation(
        user_id=user_id,
        title=title,
        original_filename=original_filename,
        content_hash=content_hash,
        message_count=len(chat.messages),
        first_message_at=min(sent_times),
        last_message_at=max(sent_times),
        date_order=chat.detected_date_order,
        date_order_ambiguous=chat.date_order_ambiguous,
    )
    db.add(conversation)
    db.flush()  # assigns conversation.id; the (user_id, content_hash) unique constraint fires here

    db.execute(  # one bulk INSERT for all messages
        insert(ConversationMessage),
        [
            {
                "conversation_id": conversation.id,
                "position": position,
                "sent_at": message.timestamp,
                "sender": message.sender,
                "content": message.content,
            }
            for position, message in enumerate(chat.messages)
        ],
    )
    return conversation


def append_messages(db: Session, conversation: Conversation, messages: Sequence[Message]) -> bool:
    """Add messages after the conversation's last one, and update its count and time range.

    `conversation` must have been read in this transaction after lock_user. Its message_count guards
    the UPDATE: False, with nothing written, when the stored count differs by now or the conversation
    is gone. New positions continue from the old count; first/last_message_at stay the earliest and
    latest times of all messages. UNIQUE (conversation_id, position) remains the final safeguard.
    """
    if not messages:
        raise ValueError("Nothing to append.")
    count = conversation.message_count
    times = [message.timestamp for message in messages]
    updated = db.execute(
        update(Conversation)
        .where(
            Conversation.id == conversation.id,
            Conversation.user_id == conversation.user_id,
            Conversation.message_count == count,
        )
        .values(
            message_count=count + len(messages),
            first_message_at=min(conversation.first_message_at, *times),
            last_message_at=max(conversation.last_message_at, *times),
        )
        .execution_options(synchronize_session=False)  # the caller refreshes the conversation
    )
    if updated.rowcount != 1:
        return False
    db.execute(
        insert(ConversationMessage),
        [
            {
                "conversation_id": conversation.id,
                "position": count + offset,
                "sent_at": message.timestamp,
                "sender": message.sender,
                "content": message.content,
            }
            for offset, message in enumerate(messages)
        ],
    )
    return True


def get_conversation_by_hash(db: Session, user_id: int, content_hash: str) -> Conversation | None:
    return db.scalars(
        select(Conversation).where(
            Conversation.user_id == user_id, Conversation.content_hash == content_hash
        )
    ).first()


def get_conversation(db: Session, user_id: int, conversation_id: int) -> Conversation | None:
    """None when the conversation does not exist or belongs to another user."""
    return db.scalars(
        select(Conversation).where(
            Conversation.id == conversation_id, Conversation.user_id == user_id
        )
    ).first()


def list_conversations(db: Session, user_id: int) -> list[Conversation]:
    """The user's conversations, most recently imported first."""
    return list(db.scalars(
        select(Conversation)
        .where(Conversation.user_id == user_id)
        .order_by(Conversation.imported_at.desc(), Conversation.id.desc())
    ))


def _owned_messages(user_id: int, conversation_id: int | None = None):
    """Messages of one conversation (or of all the user's), joined so only their owner can reach them."""
    query = (
        select(ConversationMessage)
        .join(Conversation, Conversation.id == ConversationMessage.conversation_id)
        .where(Conversation.user_id == user_id)
    )
    return query if conversation_id is None else query.where(ConversationMessage.conversation_id == conversation_id)


def get_messages(
    db: Session, user_id: int, conversation_id: int, *, offset: int = 0, limit: int = 200
) -> list[ConversationMessage]:
    """A page of messages in export order; empty for another user's conversation."""
    return list(db.scalars(
        _owned_messages(user_id, conversation_id)
        .where(ConversationMessage.position >= offset)
        .order_by(ConversationMessage.position)
        .limit(limit)
    ))


def get_participants(db: Session, user_id: int, conversation_id: int) -> list[tuple[str, int]]:
    """(sender, message count) per sender, most messages first. System messages are left out."""
    message_count = func.count()
    rows = db.execute(
        _owned_messages(user_id, conversation_id)
        .with_only_columns(ConversationMessage.sender, message_count)
        .where(ConversationMessage.sender.is_not(None))
        .group_by(ConversationMessage.sender)
        .order_by(message_count.desc(), ConversationMessage.sender)
    )
    return [(sender, count) for sender, count in rows]


def delete_conversation(db: Session, user_id: int, conversation_id: int) -> bool:
    """Delete one of the user's conversations; its messages go with it (ON DELETE CASCADE)."""
    result = db.execute(
        delete(Conversation).where(
            Conversation.id == conversation_id, Conversation.user_id == user_id
        )
    )
    return result.rowcount == 1


class UserConversations:
    """One user's stored conversations, read the way app.domain.continuity.Store describes."""

    def __init__(self, db: Session, user_id: int) -> None:
        self.db = db
        self.user_id = user_id

    def conversations(self) -> list[Conversation]:
        return list_conversations(self.db, self.user_id)

    def tails(self, length: int) -> dict[int, list[ConversationMessage]]:
        """Each conversation's last `length` messages. Positions are exactly 0 .. message_count - 1."""
        rows = self.db.scalars(
            _owned_messages(self.user_id)
            .where(ConversationMessage.position >= Conversation.message_count - length)
            .order_by(ConversationMessage.conversation_id, ConversationMessage.position)
        )
        tails: dict[int, list[ConversationMessage]] = defaultdict(list)
        for message in rows:
            tails[message.conversation_id].append(message)
        return dict(tails)

    def messages_between(
        self, start: datetime, end: datetime, conversation_id: int | None = None
    ) -> list[ConversationMessage]:
        return list(self.db.scalars(
            _owned_messages(self.user_id, conversation_id)
            .where(ConversationMessage.sent_at >= start, ConversationMessage.sent_at < end)
            .order_by(ConversationMessage.conversation_id, ConversationMessage.position)
        ))

    def run(self, conversation_id: int, first_position: int, length: int) -> list[ConversationMessage]:
        return get_messages(self.db, self.user_id, conversation_id, offset=first_position, limit=length)

    def participants(self, conversation_id: int) -> list[str]:
        return [sender for sender, _ in get_participants(self.db, self.user_id, conversation_id)]
