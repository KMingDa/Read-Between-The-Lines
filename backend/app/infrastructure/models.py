"""SQLAlchemy table mappings. Schema changes go through Alembic (backend/migrations)."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, UniqueConstraint, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(
        primary_key=True,
        index=True,
    )

    email: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        index=True,
        nullable=False,
    )

    username: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    password_hash: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


# Imported message times are naive: WhatsApp exports carry the sender's local clock time and
# no time zone, so they are stored exactly as written. Intervals across a daylight-saving
# change can therefore be off by the size of that change.


class Conversation(Base):
    """One imported chat export, owned by one user."""

    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("user_id", "content_hash", name="uq_conversations_user_id_content_hash"),
        CheckConstraint("date_order IN ('day_first', 'month_first')", name="ck_conversations_date_order"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(20), server_default="whatsapp")
    title: Mapped[str] = mapped_column(String(255))
    original_filename: Mapped[str] = mapped_column(String(255))
    content_hash: Mapped[str] = mapped_column(String(64))  # SHA-256 of the normalised export text
    message_count: Mapped[int]  # every stored message, system messages included
    first_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))  # earliest sent_at
    last_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))  # latest sent_at
    date_order: Mapped[str] = mapped_column(String(11))  # how the export's dates were read
    date_order_ambiguous: Mapped[bool]  # True when day_first was assumed without evidence
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConversationMessage(Base):
    """One message of an imported conversation. sender is None for system messages."""

    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "position", name="uq_messages_conversation_id_position"),
        # Finds stored messages by time when a newer export is matched against a conversation.
        Index("ix_messages_conversation_id_sent_at", "conversation_id", "sent_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    # 0-based export order: the only message order. Never sort by sent_at; clock times repeat
    # and can go backwards (daylight saving).
    position: Mapped[int]
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    sender: Mapped[str | None] = mapped_column(Text)  # TEXT: parsed names have no length limit
    content: Mapped[str] = mapped_column(Text)


class ImportBatch(Base):
    """One import attempt and its outcome: the import history. The uploaded file is never stored.

    Rows of a deleted conversation go with it (ON DELETE CASCADE), so its file can be imported again.
    """

    __tablename__ = "import_batches"
    __table_args__ = (
        CheckConstraint(
            "status IN ('created', 'appended', 'unchanged', 'needs_confirmation', 'rejected', 'failed')",
            name="ck_import_batches_status",
        ),
        Index("ix_import_batches_user_id_file_hash", "user_id", "file_hash"),  # the duplicate-file check
        Index("ix_import_batches_conversation_id", "conversation_id"),  # the cascade from conversations
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # None when no single conversation was involved, or when it was written before the import lock
    conversation_id: Mapped[int | None] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    file_hash: Mapped[str | None] = mapped_column(String(64))  # fingerprint(); None if the file was unreadable
    original_filename: Mapped[str | None] = mapped_column(String(255))  # None if the name was unusable
    status: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(40))  # e.g. identical_looking, already_imported
    parsed_count: Mapped[int | None]  # messages in the export
    added_count: Mapped[int | None]  # messages written
    skipped_count: Mapped[int | None]  # identical-looking messages left out
    changed_count: Mapped[int | None]  # matched messages whose text differs; the stored text was kept
    first_position: Mapped[int | None]  # position of the first message written
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
