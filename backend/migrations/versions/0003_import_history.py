"""Import history, and an index for finding a conversation's messages by time.

import_batches has one row per import attempt (created, appended, unchanged, needs_confirmation,
rejected, failed); the uploaded file itself is never stored. Rows of a deleted conversation go with
it. Each existing conversation gets one 'created' row with its content_hash, so a file imported
before this revision still counts as already imported.

messages (conversation_id, sent_at) lets an import find stored messages of a given minute.

Additive only: no existing column, constraint or row is changed.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: Union[str, Sequence[str], None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "import_batches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("conversation_id", sa.Integer(), nullable=True),
        sa.Column("file_hash", sa.String(length=64), nullable=True),
        sa.Column("original_filename", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("reason", sa.String(length=40), nullable=True),
        sa.Column("parsed_count", sa.Integer(), nullable=True),
        sa.Column("added_count", sa.Integer(), nullable=True),
        sa.Column("skipped_count", sa.Integer(), nullable=True),
        sa.Column("changed_count", sa.Integer(), nullable=True),
        sa.Column("first_position", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('created', 'appended', 'unchanged', 'needs_confirmation', 'rejected', 'failed')",
            name="ck_import_batches_status",
        ),
    )
    op.create_index("ix_import_batches_user_id_file_hash", "import_batches", ["user_id", "file_hash"])
    op.create_index("ix_import_batches_conversation_id", "import_batches", ["conversation_id"])
    op.create_index("ix_messages_conversation_id_sent_at", "messages", ["conversation_id", "sent_at"])

    # One 'created' row per existing conversation, dated when it was imported.
    op.execute(
        "INSERT INTO import_batches (user_id, conversation_id, file_hash, original_filename, status, "
        "parsed_count, added_count, first_position, created_at) "
        "SELECT user_id, id, content_hash, original_filename, 'created', message_count, message_count, 0, "
        "imported_at FROM conversations ORDER BY id"
    )


def downgrade() -> None:
    op.drop_index("ix_messages_conversation_id_sent_at", table_name="messages")
    op.drop_table("import_batches")  # its indexes go with it
