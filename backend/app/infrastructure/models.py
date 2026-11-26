"""SQLAlchemy table mappings. Schema changes go through Alembic (backend/migrations)."""

from datetime import datetime

from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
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


# Profiles. Neither table has a user_id: ownership always comes from the conversation, and every
# query joins conversations and filters by its user, exactly as for messages.


class Participant(Base):
    """One sender of one conversation, created the first time its participants are read.

    measured_message_count and measured_method_version record the last refresh of the measured facts
    (app.domain.chat_facts): how many messages it covered and which method it used. Both are NULL
    until the first refresh, and are always set together.
    """

    __tablename__ = "participants"
    __table_args__ = (
        UniqueConstraint("conversation_id", "sender", name="uq_participants_conversation_id_sender"),
        UniqueConstraint("id", "conversation_id", name="uq_participants_id_conversation_id"),  # target of facts' link
        CheckConstraint("length(sender) > 0", name="ck_participants_sender_not_empty"),
        CheckConstraint(
            "measured_message_count IS NULL OR measured_message_count >= 0", name="ck_participants_measured_count"
        ),
        CheckConstraint(
            "(measured_message_count IS NULL) = (measured_method_version IS NULL)",
            name="ck_participants_measured_together",
        ),
        CheckConstraint(
            "measured_method_version IS NULL OR measured_method_version >= 1", name="ck_participants_method_version"
        ),
        # At most one "You are" per conversation.
        Index(
            "uq_participants_one_self", "conversation_id", unique=True,
            postgresql_where=text("is_self"), sqlite_where=text("is_self"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    sender: Mapped[str] = mapped_column(Text)  # exactly as in messages.sender
    is_self: Mapped[bool] = mapped_column(server_default=text("false"))  # the participant marked "You are"
    measured_message_count: Mapped[int | None]
    measured_method_version: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProfileFact(Base):
    """One version of a fact about a participant, or about the relationship when participant_id is None.

    Each version points to the one that replaced it (superseded_by_id), so links run from older to
    newer and the version without a successor is the current one (active, or retired for a measured
    fact). Deleting a version cascades to every older version, so deleting the current one removes
    its whole history. IDs only grow, so superseded_by_id > id keeps every history a straight chain.
    """

    __tablename__ = "profile_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["participant_id", "conversation_id"], ["participants.id", "participants.conversation_id"],
            ondelete="CASCADE", name="fk_profile_facts_participant",
        ),
        ForeignKeyConstraint(
            ["superseded_by_id", "conversation_id"], ["profile_facts.id", "profile_facts.conversation_id"],
            ondelete="CASCADE", name="fk_profile_facts_successor",
        ),
        UniqueConstraint("id", "conversation_id", name="uq_profile_facts_id_conversation_id"),
        UniqueConstraint("superseded_by_id", name="uq_profile_facts_superseded_by_id"),
        CheckConstraint("superseded_by_id IS NULL OR superseded_by_id > id", name="ck_profile_facts_successor_is_newer"),
        CheckConstraint(
            "(source = 'chat_observed' AND participant_id IS NOT NULL AND metric IS NOT NULL "
            "AND data IS NOT NULL AND basis_message_count IS NOT NULL) "
            "OR (source = 'user_provided' AND metric IS NULL AND data IS NULL AND basis_message_count IS NULL)",
            name="ck_profile_facts_shape",
        ),
        CheckConstraint(
            "metric IS NULL OR metric IN ('message_share', 'typical_length', 'sessions_started', 'reply_time')",
            name="ck_profile_facts_metric",
        ),
        CheckConstraint(
            "category IN ('communication_preference', 'interaction_pattern', 'background', 'relationship_context')",
            name="ck_profile_facts_category",
        ),
        CheckConstraint("setting IN ('online', 'in_person', 'general')", name="ck_profile_facts_setting"),
        CheckConstraint("status IN ('active', 'superseded', 'retired')", name="ck_profile_facts_status"),
        CheckConstraint(
            "(status = 'superseded') = (superseded_by_id IS NOT NULL)", name="ck_profile_facts_superseded_has_successor"
        ),
        CheckConstraint("status <> 'retired' OR source = 'chat_observed'", name="ck_profile_facts_retired_is_measured"),
        CheckConstraint("length(statement) BETWEEN 1 AND 500", name="ck_profile_facts_statement_length"),
        CheckConstraint("basis_message_count IS NULL OR basis_message_count >= 0", name="ck_profile_facts_basis"),
        # One current measured value per participant and metric; history and people's notes are not limited.
        Index(
            "uq_profile_facts_current_measure", "participant_id", "metric", unique=True,
            postgresql_where=text("source = 'chat_observed' AND status = 'active'"),
            sqlite_where=text("source = 'chat_observed' AND status = 'active'"),
        ),
        Index("ix_profile_facts_conversation_participant", "conversation_id", "participant_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    participant_id: Mapped[int | None]  # None: a fact about the relationship
    source: Mapped[str] = mapped_column(String(20))  # chat_observed (measured) or user_provided
    category: Mapped[str] = mapped_column(String(30))
    setting: Mapped[str] = mapped_column(String(20))  # online, in_person or general
    statement: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))  # active, superseded or retired
    # Measured facts only: which metric, {"method", "value", "sample"}, and how many messages it covered.
    metric: Mapped[str | None] = mapped_column(String(40))
    data: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))  # None is SQL NULL, never JSON null
    basis_message_count: Mapped[int | None]
    superseded_by_id: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
