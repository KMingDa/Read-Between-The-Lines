"""Profiles: participants and their facts.

participants has one row per sender per conversation, created by the app the first time a
conversation's participants are read, so this revision needs no backfill. It records the saved
"You are" (at most one per conversation) and the last refresh of the measured facts.

profile_facts holds versioned facts about a participant, or about the relationship when
participant_id is NULL: people's own notes (user_provided) and measured facts (chat_observed).
Versions link from older to newer through superseded_by_id; deleting a version cascades to every
older one. Neither table has a user_id: ownership comes from the conversation.

Additive only: no existing table, column, constraint or row is changed.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-25
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CURRENT_MEASURE = "source = 'chat_observed' AND status = 'active'"


def upgrade() -> None:
    op.create_table(
        "participants",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("conversation_id", sa.Integer(), nullable=False),
        sa.Column("sender", sa.Text(), nullable=False),
        sa.Column("is_self", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("measured_message_count", sa.Integer(), nullable=True),
        sa.Column("measured_method_version", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conversation_id", "sender", name="uq_participants_conversation_id_sender"),
        sa.UniqueConstraint("id", "conversation_id", name="uq_participants_id_conversation_id"),
        sa.CheckConstraint("length(sender) > 0", name="ck_participants_sender_not_empty"),
        sa.CheckConstraint(
            "measured_message_count IS NULL OR measured_message_count >= 0", name="ck_participants_measured_count"
        ),
        sa.CheckConstraint(
            "(measured_message_count IS NULL) = (measured_method_version IS NULL)",
            name="ck_participants_measured_together",
        ),
        sa.CheckConstraint(
            "measured_method_version IS NULL OR measured_method_version >= 1", name="ck_participants_method_version"
        ),
    )
    op.create_index(
        "uq_participants_one_self", "participants", ["conversation_id"], unique=True,
        postgresql_where=sa.text("is_self"), sqlite_where=sa.text("is_self"),
    )

    op.create_table(
        "profile_facts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("conversation_id", sa.Integer(), nullable=False),
        sa.Column("participant_id", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("category", sa.String(length=30), nullable=False),
        sa.Column("setting", sa.String(length=20), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("metric", sa.String(length=40), nullable=True),
        sa.Column("data", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("basis_message_count", sa.Integer(), nullable=True),
        sa.Column("superseded_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["participant_id", "conversation_id"], ["participants.id", "participants.conversation_id"],
            ondelete="CASCADE", name="fk_profile_facts_participant",
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by_id", "conversation_id"], ["profile_facts.id", "profile_facts.conversation_id"],
            ondelete="CASCADE", name="fk_profile_facts_successor",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "conversation_id", name="uq_profile_facts_id_conversation_id"),
        sa.UniqueConstraint("superseded_by_id", name="uq_profile_facts_superseded_by_id"),
        sa.CheckConstraint(
            "superseded_by_id IS NULL OR superseded_by_id > id", name="ck_profile_facts_successor_is_newer"
        ),
        sa.CheckConstraint(
            "(source = 'chat_observed' AND participant_id IS NOT NULL AND metric IS NOT NULL "
            "AND data IS NOT NULL AND basis_message_count IS NOT NULL) "
            "OR (source = 'user_provided' AND metric IS NULL AND data IS NULL AND basis_message_count IS NULL)",
            name="ck_profile_facts_shape",
        ),
        sa.CheckConstraint(
            "metric IS NULL OR metric IN ('message_share', 'typical_length', 'sessions_started', 'reply_time')",
            name="ck_profile_facts_metric",
        ),
        sa.CheckConstraint(
            "category IN ('communication_preference', 'interaction_pattern', 'background', 'relationship_context')",
            name="ck_profile_facts_category",
        ),
        sa.CheckConstraint("setting IN ('online', 'in_person', 'general')", name="ck_profile_facts_setting"),
        sa.CheckConstraint("status IN ('active', 'superseded', 'retired')", name="ck_profile_facts_status"),
        sa.CheckConstraint(
            "(status = 'superseded') = (superseded_by_id IS NOT NULL)",
            name="ck_profile_facts_superseded_has_successor",
        ),
        sa.CheckConstraint(
            "status <> 'retired' OR source = 'chat_observed'", name="ck_profile_facts_retired_is_measured"
        ),
        sa.CheckConstraint("length(statement) BETWEEN 1 AND 500", name="ck_profile_facts_statement_length"),
        sa.CheckConstraint("basis_message_count IS NULL OR basis_message_count >= 0", name="ck_profile_facts_basis"),
    )
    op.create_index(
        "uq_profile_facts_current_measure", "profile_facts", ["participant_id", "metric"], unique=True,
        postgresql_where=sa.text(CURRENT_MEASURE), sqlite_where=sa.text(CURRENT_MEASURE),
    )
    op.create_index(
        "ix_profile_facts_conversation_participant", "profile_facts", ["conversation_id", "participant_id", "status"]
    )


def downgrade() -> None:
    op.drop_table("profile_facts")  # its indexes go with it
    op.drop_table("participants")
