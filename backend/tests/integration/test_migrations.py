"""Alembic migrations against the disposable PostgreSQL test service (fixtures in conftest.py),
never the development database.

    docker compose -f infra/docker-compose.yml --profile test up -d db-test
    pytest -m postgres
"""

from datetime import datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.domain.imports import fingerprint
from app.infrastructure.models import Base
from app.services import conversation_service

pytestmark = pytest.mark.postgres

BACKEND_DIR = Path(__file__).resolve().parents[2]
# The users table as create_all has built it from the User model since 714eeac, which is how the
# development database got it. Its column types, nullability and indexes were also checked
# read-only against the development database on 2026-11-18.
EXPECTED_USERS = {
    "columns": [
        ("id", "integer", None, "NO", "nextval('users_id_seq'::regclass)"),
        ("email", "character varying", 255, "NO", None),
        ("username", "character varying", 50, "NO", None),
        ("password_hash", "character varying", 255, "NO", None),
        ("created_at", "timestamp with time zone", None, "NO", "now()"),
    ],
    "constraints": [("users_pkey", "PRIMARY KEY (id)")],
    "indexes": [
        ("ix_users_email", "CREATE UNIQUE INDEX ix_users_email ON public.users USING btree (email)"),
        ("ix_users_id", "CREATE INDEX ix_users_id ON public.users USING btree (id)"),
        ("users_pkey", "CREATE UNIQUE INDEX users_pkey ON public.users USING btree (id)"),
    ],
    "id_sequence": ("public.users_id_seq", "integer"),
}

EXPECTED_CONVERSATIONS = {
    "columns": [
        ("id", "integer", None, "NO", "nextval('conversations_id_seq'::regclass)"),
        ("user_id", "integer", None, "NO", None),
        ("source", "character varying", 20, "NO", "'whatsapp'::character varying"),
        ("title", "character varying", 255, "NO", None),
        ("original_filename", "character varying", 255, "NO", None),
        ("content_hash", "character varying", 64, "NO", None),
        ("message_count", "integer", None, "NO", None),
        ("first_message_at", "timestamp without time zone", None, "NO", None),
        ("last_message_at", "timestamp without time zone", None, "NO", None),
        ("date_order", "character varying", 11, "NO", None),
        ("date_order_ambiguous", "boolean", None, "NO", None),
        ("imported_at", "timestamp with time zone", None, "NO", "now()"),
    ],
    "constraints": [
        (
            "ck_conversations_date_order",
            "CHECK (((date_order)::text = ANY ((ARRAY['day_first'::character varying, "
            "'month_first'::character varying])::text[])))",
        ),
        ("conversations_pkey", "PRIMARY KEY (id)"),
        ("conversations_user_id_fkey", "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE"),
        ("uq_conversations_user_id_content_hash", "UNIQUE (user_id, content_hash)"),
    ],
    "indexes": [
        ("conversations_pkey", "CREATE UNIQUE INDEX conversations_pkey ON public.conversations USING btree (id)"),
        (
            "uq_conversations_user_id_content_hash",
            "CREATE UNIQUE INDEX uq_conversations_user_id_content_hash "
            "ON public.conversations USING btree (user_id, content_hash)",
        ),
    ],
    "id_sequence": ("public.conversations_id_seq", "integer"),
}

EXPECTED_MESSAGES = {
    "columns": [
        ("id", "integer", None, "NO", "nextval('messages_id_seq'::regclass)"),
        ("conversation_id", "integer", None, "NO", None),
        ("position", "integer", None, "NO", None),
        ("sent_at", "timestamp without time zone", None, "NO", None),
        ("sender", "text", None, "YES", None),
        ("content", "text", None, "NO", None),
    ],
    "constraints": [
        (
            "messages_conversation_id_fkey",
            "FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE",
        ),
        ("messages_pkey", "PRIMARY KEY (id)"),
        ("uq_messages_conversation_id_position", 'UNIQUE (conversation_id, "position")'),
    ],
    "indexes": [
        ("messages_pkey", "CREATE UNIQUE INDEX messages_pkey ON public.messages USING btree (id)"),
        (
            "uq_messages_conversation_id_position",
            "CREATE UNIQUE INDEX uq_messages_conversation_id_position "
            'ON public.messages USING btree (conversation_id, "position")',
        ),
    ],
    "id_sequence": ("public.messages_id_seq", "integer"),
}
# 0003 adds this index to messages and changes nothing else there.
MESSAGES_TIME_INDEX = (
    "ix_messages_conversation_id_sent_at",
    "CREATE INDEX ix_messages_conversation_id_sent_at ON public.messages USING btree (conversation_id, sent_at)",
)

EXPECTED_IMPORT_BATCHES = {
    "columns": [
        ("id", "integer", None, "NO", "nextval('import_batches_id_seq'::regclass)"),
        ("user_id", "integer", None, "NO", None),
        ("conversation_id", "integer", None, "YES", None),
        ("file_hash", "character varying", 64, "YES", None),
        ("original_filename", "character varying", 255, "YES", None),
        ("status", "character varying", 20, "NO", None),
        ("reason", "character varying", 40, "YES", None),
        ("parsed_count", "integer", None, "YES", None),
        ("added_count", "integer", None, "YES", None),
        ("skipped_count", "integer", None, "YES", None),
        ("changed_count", "integer", None, "YES", None),
        ("first_position", "integer", None, "YES", None),
        ("created_at", "timestamp with time zone", None, "NO", "now()"),
    ],
    "constraints": [
        (
            "ck_import_batches_status",
            "CHECK (((status)::text = ANY ((ARRAY['created'::character varying, 'appended'::character varying, "
            "'unchanged'::character varying, 'needs_confirmation'::character varying, "
            "'rejected'::character varying, 'failed'::character varying])::text[])))",
        ),
        (
            "import_batches_conversation_id_fkey",
            "FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE",
        ),
        ("import_batches_pkey", "PRIMARY KEY (id)"),
        ("import_batches_user_id_fkey", "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE"),
    ],
    "indexes": [
        ("import_batches_pkey", "CREATE UNIQUE INDEX import_batches_pkey ON public.import_batches USING btree (id)"),
        (
            "ix_import_batches_conversation_id",
            "CREATE INDEX ix_import_batches_conversation_id ON public.import_batches USING btree (conversation_id)",
        ),
        (
            "ix_import_batches_user_id_file_hash",
            "CREATE INDEX ix_import_batches_user_id_file_hash "
            "ON public.import_batches USING btree (user_id, file_hash)",
        ),
    ],
    "id_sequence": ("public.import_batches_id_seq", "integer"),
}

# 0004: the S1 design's SQL, as PostgreSQL reports it back.
EXPECTED_PARTICIPANTS = {
    "columns": [
        ("id", "integer", None, "NO", "nextval('participants_id_seq'::regclass)"),
        ("conversation_id", "integer", None, "NO", None),
        ("sender", "text", None, "NO", None),
        ("is_self", "boolean", None, "NO", "false"),
        ("measured_message_count", "integer", None, "YES", None),
        ("measured_method_version", "integer", None, "YES", None),
        ("created_at", "timestamp with time zone", None, "NO", "now()"),
    ],
    "constraints": [
        ("ck_participants_measured_count", "CHECK (((measured_message_count IS NULL) OR (measured_message_count >= 0)))"),
        (
            "ck_participants_measured_together",
            "CHECK (((measured_message_count IS NULL) = (measured_method_version IS NULL)))",
        ),
        (
            "ck_participants_method_version",
            "CHECK (((measured_method_version IS NULL) OR (measured_method_version >= 1)))",
        ),
        ("ck_participants_sender_not_empty", "CHECK ((length(sender) > 0))"),
        (
            "participants_conversation_id_fkey",
            "FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE",
        ),
        ("participants_pkey", "PRIMARY KEY (id)"),
        ("uq_participants_conversation_id_sender", "UNIQUE (conversation_id, sender)"),
        ("uq_participants_id_conversation_id", "UNIQUE (id, conversation_id)"),
    ],
    "indexes": [
        ("participants_pkey", "CREATE UNIQUE INDEX participants_pkey ON public.participants USING btree (id)"),
        (
            "uq_participants_conversation_id_sender",
            "CREATE UNIQUE INDEX uq_participants_conversation_id_sender "
            "ON public.participants USING btree (conversation_id, sender)",
        ),
        (
            "uq_participants_id_conversation_id",
            "CREATE UNIQUE INDEX uq_participants_id_conversation_id ON public.participants USING btree (id, conversation_id)",
        ),
        (
            "uq_participants_one_self",
            "CREATE UNIQUE INDEX uq_participants_one_self ON public.participants USING btree (conversation_id) WHERE is_self",
        ),
    ],
    "id_sequence": ("public.participants_id_seq", "integer"),
}

EXPECTED_PROFILE_FACTS = {
    "columns": [
        ("id", "integer", None, "NO", "nextval('profile_facts_id_seq'::regclass)"),
        ("conversation_id", "integer", None, "NO", None),
        ("participant_id", "integer", None, "YES", None),
        ("source", "character varying", 20, "NO", None),
        ("category", "character varying", 30, "NO", None),
        ("setting", "character varying", 20, "NO", None),
        ("statement", "text", None, "NO", None),
        ("status", "character varying", 20, "NO", None),
        ("metric", "character varying", 40, "YES", None),
        ("data", "json", None, "YES", None),
        ("basis_message_count", "integer", None, "YES", None),
        ("superseded_by_id", "integer", None, "YES", None),
        ("created_at", "timestamp with time zone", None, "NO", "now()"),
        ("updated_at", "timestamp with time zone", None, "NO", "now()"),
    ],
    "constraints": [
        ("ck_profile_facts_basis", "CHECK (((basis_message_count IS NULL) OR (basis_message_count >= 0)))"),
        (
            "ck_profile_facts_category",
            "CHECK (((category)::text = ANY ((ARRAY['communication_preference'::character varying, "
            "'interaction_pattern'::character varying, 'background'::character varying, "
            "'relationship_context'::character varying])::text[])))",
        ),
        (
            "ck_profile_facts_metric",
            "CHECK (((metric IS NULL) OR ((metric)::text = ANY ((ARRAY['message_share'::character varying, "
            "'typical_length'::character varying, 'sessions_started'::character varying, "
            "'reply_time'::character varying])::text[]))))",
        ),
        (
            "ck_profile_facts_retired_is_measured",
            "CHECK ((((status)::text <> 'retired'::text) OR ((source)::text = 'chat_observed'::text)))",
        ),
        (
            "ck_profile_facts_setting",
            "CHECK (((setting)::text = ANY ((ARRAY['online'::character varying, 'in_person'::character varying, "
            "'general'::character varying])::text[])))",
        ),
        (
            "ck_profile_facts_shape",
            "CHECK (((((source)::text = 'chat_observed'::text) AND (participant_id IS NOT NULL) AND "
            "(metric IS NOT NULL) AND (data IS NOT NULL) AND (basis_message_count IS NOT NULL)) OR "
            "(((source)::text = 'user_provided'::text) AND (metric IS NULL) AND (data IS NULL) AND "
            "(basis_message_count IS NULL))))",
        ),
        ("ck_profile_facts_statement_length", "CHECK (((length(statement) >= 1) AND (length(statement) <= 500)))"),
        (
            "ck_profile_facts_status",
            "CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'superseded'::character varying, "
            "'retired'::character varying])::text[])))",
        ),
        ("ck_profile_facts_successor_is_newer", "CHECK (((superseded_by_id IS NULL) OR (superseded_by_id > id)))"),
        (
            "ck_profile_facts_superseded_has_successor",
            "CHECK ((((status)::text = 'superseded'::text) = (superseded_by_id IS NOT NULL)))",
        ),
        (
            "fk_profile_facts_participant",
            "FOREIGN KEY (participant_id, conversation_id) REFERENCES participants(id, conversation_id) "
            "ON DELETE CASCADE",
        ),
        (
            "fk_profile_facts_successor",
            "FOREIGN KEY (superseded_by_id, conversation_id) REFERENCES profile_facts(id, conversation_id) "
            "ON DELETE CASCADE",
        ),
        (
            "profile_facts_conversation_id_fkey",
            "FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE",
        ),
        ("profile_facts_pkey", "PRIMARY KEY (id)"),
        ("uq_profile_facts_id_conversation_id", "UNIQUE (id, conversation_id)"),
        ("uq_profile_facts_superseded_by_id", "UNIQUE (superseded_by_id)"),
    ],
    "indexes": [
        (
            "ix_profile_facts_conversation_participant",
            "CREATE INDEX ix_profile_facts_conversation_participant "
            "ON public.profile_facts USING btree (conversation_id, participant_id, status)",
        ),
        ("profile_facts_pkey", "CREATE UNIQUE INDEX profile_facts_pkey ON public.profile_facts USING btree (id)"),
        (
            "uq_profile_facts_current_measure",
            "CREATE UNIQUE INDEX uq_profile_facts_current_measure ON public.profile_facts USING btree "
            "(participant_id, metric) WHERE (((source)::text = 'chat_observed'::text) AND "
            "((status)::text = 'active'::text))",
        ),
        (
            "uq_profile_facts_id_conversation_id",
            "CREATE UNIQUE INDEX uq_profile_facts_id_conversation_id "
            "ON public.profile_facts USING btree (id, conversation_id)",
        ),
        (
            "uq_profile_facts_superseded_by_id",
            "CREATE UNIQUE INDEX uq_profile_facts_superseded_by_id ON public.profile_facts USING btree (superseded_by_id)",
        ),
    ],
    "id_sequence": ("public.profile_facts_id_seq", "integer"),
}
PROFILE_TABLES = {"participants", "profile_facts"}
PHASE_3_TABLES = {"alembic_version", "users", "conversations", "messages", "import_batches"}
ALL_TABLES = PHASE_3_TABLES | PROFILE_TABLES


@pytest.fixture
def engine(empty_postgres) -> Engine:
    """The disposable test database, emptied before each test (see conftest.py)."""
    return empty_postgres


def alembic_config(connection: Connection) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.attributes["connection"] = connection
    return config


def upgrade(engine: Engine, revision: str = "head") -> None:
    with engine.begin() as connection:
        command.upgrade(alembic_config(connection), revision)


def snapshot(connection: Connection, table: str) -> dict:
    """Columns, constraints, indexes and id sequence of a table, read from the Postgres catalog."""
    params = {"table": table}
    columns = connection.execute(text(
        "SELECT column_name, data_type, character_maximum_length, is_nullable, column_default "
        "FROM information_schema.columns WHERE table_schema = 'public' AND table_name = :table "
        "ORDER BY ordinal_position"
    ), params).all()
    constraints = connection.execute(text(
        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid = to_regclass('public.' || :table) ORDER BY conname"
    ), params).all()
    indexes = connection.execute(text(
        "SELECT indexname, indexdef FROM pg_indexes "
        "WHERE schemaname = 'public' AND tablename = :table ORDER BY indexname"
    ), params).all()
    sequence = connection.execute(text(
        "SELECT s.schemaname || '.' || s.sequencename, s.data_type::text FROM pg_sequences s "
        "WHERE s.schemaname || '.' || s.sequencename = pg_get_serial_sequence('public.' || :table, 'id')"
    ), params).one()
    return {
        "columns": [tuple(row) for row in columns],
        "constraints": [tuple(row) for row in constraints],
        "indexes": [tuple(row) for row in indexes],
        "id_sequence": tuple(sequence),
    }


def table_names(connection: Connection) -> set[str]:
    return set(connection.execute(text(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
    )).scalars())


def add_user(connection: Connection, email: str = "a@example.com") -> int:
    return connection.execute(text(
        "INSERT INTO users (email, username, password_hash) VALUES (:email, 'user', '$argon2id$x') "
        "RETURNING id"
    ), {"email": email}).scalar()


def add_conversation(
    connection: Connection, user_id: int, content_hash: str = "h" * 64, *, message_count: int = 1, filename="chat.txt"
) -> int:
    return connection.execute(text(
        "INSERT INTO conversations (user_id, title, original_filename, content_hash, message_count, "
        "first_message_at, last_message_at, date_order, date_order_ambiguous) VALUES (:user_id, "
        "'Chat', :filename, :hash, :count, '2026-10-10 09:00', '2026-10-10 09:00', 'day_first', false) "
        "RETURNING id"
    ), {"user_id": user_id, "hash": content_hash, "count": message_count, "filename": filename}).scalar()


def add_message(connection: Connection, conversation_id: int, position: int, sent_at="2026-10-10 09:00"):
    connection.execute(text(
        "INSERT INTO messages (conversation_id, position, sent_at, sender, content) "
        "VALUES (:conversation_id, :position, :sent_at, 'Alex', 'hi')"
    ), {"conversation_id": conversation_id, "position": position, "sent_at": sent_at})


# ---------- users baseline ----------

def test_baseline_creates_users_exactly_like_the_existing_table(engine):
    upgrade(engine, "0001")

    with engine.connect() as connection:
        assert snapshot(connection, "users") == EXPECTED_USERS


def test_expected_users_schema_is_what_create_all_built(engine):
    # Rebuild the table the way init_db.py built the development database.
    with engine.begin() as connection:
        Base.metadata.tables["users"].create(connection)

    with engine.connect() as connection:
        assert snapshot(connection, "users") == EXPECTED_USERS


def test_existing_users_survive_stamp_and_upgrade(engine):
    # The development database's situation: a create_all users table holding real rows.
    with engine.begin() as connection:
        Base.metadata.tables["users"].create(connection)
        add_user(connection, "a@example.com")
        add_user(connection, "b@example.com")
        before = connection.execute(text("SELECT * FROM users ORDER BY id")).all()

    with engine.begin() as connection:
        command.stamp(alembic_config(connection), "0001")
    upgrade(engine)

    with engine.begin() as connection:
        assert connection.execute(text("SELECT * FROM users ORDER BY id")).all() == before
        assert add_user(connection, "c@example.com") == 3  # the id sequence carries on
        assert snapshot(connection, "users") == EXPECTED_USERS
        command.check(alembic_config(connection))


def test_baseline_downgrade_refuses_and_rolls_back(engine):
    upgrade(engine)
    with engine.begin() as connection:
        add_user(connection)

    with pytest.raises(RuntimeError, match="Refusing to drop the users table"):
        with engine.begin() as connection:
            command.downgrade(alembic_config(connection), "base")

    with engine.connect() as connection:
        assert table_names(connection) == ALL_TABLES
        assert connection.execute(text("SELECT count(*) FROM users")).scalar() == 1
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0004"


# ---------- full chain ----------

def test_upgrade_from_empty_database_matches_the_models(engine):
    upgrade(engine)

    with engine.begin() as connection:
        assert table_names(connection) == ALL_TABLES
        command.check(alembic_config(connection))  # raises if migrations and models differ


def test_conversation_tables_match_the_design(engine):
    upgrade(engine, "0002")

    with engine.connect() as connection:
        assert snapshot(connection, "conversations") == EXPECTED_CONVERSATIONS
        assert snapshot(connection, "messages") == EXPECTED_MESSAGES


def test_downgrade_to_baseline_removes_only_the_new_tables(engine):
    upgrade(engine)
    with engine.begin() as connection:
        add_user(connection)

    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0001")

    with engine.connect() as connection:
        assert table_names(connection) == {"alembic_version", "users"}
        assert connection.execute(text("SELECT count(*) FROM users")).scalar() == 1
    upgrade(engine)  # and the upgrade can be repeated
    with engine.connect() as connection:
        assert table_names(connection) == ALL_TABLES


# ---------- constraints on the new tables ----------

def test_deleting_cascades_from_user_to_conversations_to_messages(engine):
    upgrade(engine)
    with engine.begin() as connection:
        user = add_user(connection)
        kept = add_conversation(connection, user, "a" * 64)
        deleted = add_conversation(connection, user, "b" * 64)
        add_message(connection, kept, 0)
        add_message(connection, deleted, 0)
        add_message(connection, deleted, 1)

        connection.execute(text("DELETE FROM conversations WHERE id = :id"), {"id": deleted})
        assert connection.execute(text("SELECT conversation_id FROM messages")).scalars().all() == [kept]

        connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user})
        assert connection.execute(text("SELECT count(*) FROM conversations")).scalar() == 0
        assert connection.execute(text("SELECT count(*) FROM messages")).scalar() == 0


def test_same_export_twice_is_rejected_per_user_only(engine):
    upgrade(engine)
    with engine.begin() as connection:
        alice, bob = add_user(connection, "a@example.com"), add_user(connection, "b@example.com")
        add_conversation(connection, alice)
        add_conversation(connection, bob)  # another user may import the same file

    with pytest.raises(IntegrityError, match="uq_conversations_user_id_content_hash"):
        with engine.begin() as connection:
            add_conversation(connection, alice)


def test_message_positions_are_unique_within_a_conversation(engine):
    upgrade(engine)
    with engine.begin() as connection:
        conversation = add_conversation(connection, add_user(connection))
        add_message(connection, conversation, 0)

    with pytest.raises(IntegrityError, match="uq_messages_conversation_id_position"):
        with engine.begin() as connection:
            add_message(connection, conversation, 0)


@pytest.mark.parametrize("session_time_zone", ["UTC", "Europe/Berlin", "America/New_York", "Asia/Kolkata"])
def test_message_times_are_stored_exactly_as_written(engine, session_time_zone):
    # 02:30 on 29 March 2026 does not exist in Berlin (clocks jump to 03:00); it must still
    # come back unchanged, whatever time zone the database session uses.
    exported = datetime(2026, 3, 29, 2, 30)
    upgrade(engine)
    with engine.begin() as connection:
        connection.execute(text(f"SET TIME ZONE '{session_time_zone}'"))
        conversation = add_conversation(connection, add_user(connection))
        add_message(connection, conversation, 0, sent_at=exported)

        stored = connection.execute(text("SELECT sent_at FROM messages")).scalar()

    assert stored == exported
    assert stored.tzinfo is None


# ---------- 0003: import history ----------

def test_import_history_adds_only_what_the_design_says(engine):
    upgrade(engine)

    with engine.connect() as connection:
        assert snapshot(connection, "import_batches") == EXPECTED_IMPORT_BATCHES
        assert snapshot(connection, "conversations") == EXPECTED_CONVERSATIONS
        indexes = sorted([*EXPECTED_MESSAGES["indexes"], MESSAGES_TIME_INDEX])
        assert snapshot(connection, "messages") == dict(EXPECTED_MESSAGES, indexes=indexes)


def test_each_existing_conversation_gets_one_created_import(engine):
    upgrade(engine, "0002")
    with engine.begin() as connection:
        alice, bob = add_user(connection, "a@example.com"), add_user(connection, "b@example.com")
        first = add_conversation(connection, alice, "a" * 64, filename="one.txt")
        second = add_conversation(connection, alice, "b" * 64, message_count=2, filename="two.txt")
        add_message(connection, first, 0)
        add_message(connection, second, 0)
        add_message(connection, second, 1)
        bobs = add_conversation(connection, bob, "a" * 64)
        before = {t: connection.execute(text(f"SELECT * FROM {t} ORDER BY id")).all() for t in ("users", "conversations", "messages")}

    upgrade(engine)

    with engine.connect() as connection:
        rows = connection.execute(text(
            "SELECT b.user_id, b.conversation_id, b.file_hash, b.original_filename, b.status, b.reason, "
            "b.parsed_count, b.added_count, b.skipped_count, b.changed_count, b.first_position, "
            "b.created_at = c.imported_at FROM import_batches b JOIN conversations c ON c.id = b.conversation_id "
            "ORDER BY b.id"
        )).all()
        assert [tuple(row) for row in rows] == [
            (alice, first, "a" * 64, "one.txt", "created", None, 1, 1, None, None, 0, True),
            (alice, second, "b" * 64, "two.txt", "created", None, 2, 2, None, None, 0, True),
            (bob, bobs, "a" * 64, "chat.txt", "created", None, 1, 1, None, None, 0, True),
        ]
        after = {t: connection.execute(text(f"SELECT * FROM {t} ORDER BY id")).all() for t in ("users", "conversations", "messages")}
        assert after == before  # nothing that existed changed


def test_a_file_imported_before_the_history_existed_still_counts_as_imported(engine):
    chat = "10/10/2026, 09:00 - Alex: hi\n10/10/2026, 09:01 - Sam: hey\n"
    upgrade(engine, "0002")
    with engine.begin() as connection:
        user = add_user(connection)
        add_conversation(connection, user, fingerprint(chat))
    upgrade(engine)

    with Session(engine) as db, pytest.raises(ConflictError, match="already been imported"):
        conversation_service.import_whatsapp_export(db, user_id=user, filename="chat.txt", data=chat.encode())


def test_downgrading_0003_removes_only_the_history_and_the_index(engine):
    upgrade(engine)
    with engine.begin() as connection:
        conversation = add_conversation(connection, add_user(connection))
        add_message(connection, conversation, 0)

    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0002")

    with engine.connect() as connection:
        assert table_names(connection) == {"alembic_version", "users", "conversations", "messages"}
        assert snapshot(connection, "messages") == EXPECTED_MESSAGES
        assert connection.execute(text("SELECT count(*) FROM messages")).scalar() == 1
    upgrade(engine)  # and up again, which backfills the conversation
    with engine.connect() as connection:
        assert connection.execute(text("SELECT status FROM import_batches")).scalars().all() == ["created"]


def test_deleting_a_conversation_or_user_cascades_to_the_import_history(engine):
    upgrade(engine)
    with engine.begin() as connection:
        user = add_user(connection)
        conversation = add_conversation(connection, user)
        connection.execute(text(
            "INSERT INTO import_batches (user_id, conversation_id, status) "
            "VALUES (:user, :conversation, 'appended'), (:user, NULL, 'rejected')"
        ), {"user": user, "conversation": conversation})

        connection.execute(text("DELETE FROM conversations WHERE id = :id"), {"id": conversation})
        assert connection.execute(text("SELECT status FROM import_batches")).scalars().all() == ["rejected"]

        connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user})
        assert connection.execute(text("SELECT count(*) FROM import_batches")).scalar() == 0


def test_the_database_rejects_an_unknown_import_status(engine):
    upgrade(engine)

    with pytest.raises(IntegrityError, match="ck_import_batches_status"):
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO import_batches (user_id, status) VALUES (:user, 'imported')"),
                               {"user": add_user(connection)})


# ---------- 0004: profiles ----------

PHASE_3_DATA = ("users", "conversations", "messages", "import_batches")


def table_hashes(connection: Connection, tables) -> dict[str, str]:
    """A server-side digest of every row of each table, in id order: equal digests, equal rows."""
    # Rows are hashed as text, and timestamptz text depends on the session's time zone, which another
    # test may have left changed on a pooled connection.
    connection.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    return {
        table: connection.execute(text(
            f"SELECT md5(coalesce(string_agg(t::text, '|' ORDER BY t.id), '')) FROM {table} t"
        )).scalar()
        for table in tables
    }


def add_phase_3_data(connection: Connection) -> None:
    alice, bob = add_user(connection, "a@example.com"), add_user(connection, "b@example.com")
    first = add_conversation(connection, alice, "a" * 64, message_count=2)
    add_message(connection, first, 0)
    add_message(connection, first, 1, sent_at="2026-10-10 09:05")
    add_conversation(connection, bob, "b" * 64)
    connection.execute(text(
        "INSERT INTO import_batches (user_id, conversation_id, status, reason) "
        "VALUES (:user, :conversation, 'appended', NULL), (:user, NULL, 'rejected', 'invalid_file')"
    ), {"user": alice, "conversation": first})


def test_profiles_add_only_what_the_design_says(engine):
    upgrade(engine)

    with engine.connect() as connection:
        assert snapshot(connection, "participants") == EXPECTED_PARTICIPANTS
        assert snapshot(connection, "profile_facts") == EXPECTED_PROFILE_FACTS
        # and nothing that existed changed
        assert snapshot(connection, "users") == EXPECTED_USERS
        assert snapshot(connection, "conversations") == EXPECTED_CONVERSATIONS
        indexes = sorted([*EXPECTED_MESSAGES["indexes"], MESSAGES_TIME_INDEX])
        assert snapshot(connection, "messages") == dict(EXPECTED_MESSAGES, indexes=indexes)
        assert snapshot(connection, "import_batches") == EXPECTED_IMPORT_BATCHES


def test_upgrading_to_0004_changes_no_existing_row_and_backfills_nothing(engine):
    upgrade(engine, "0003")
    with engine.begin() as connection:
        add_phase_3_data(connection)
        before = table_hashes(connection, PHASE_3_DATA)

    upgrade(engine)

    with engine.connect() as connection:
        assert table_hashes(connection, PHASE_3_DATA) == before
        assert connection.execute(text("SELECT count(*) FROM participants")).scalar() == 0
        assert connection.execute(text("SELECT count(*) FROM profile_facts")).scalar() == 0
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0004"


def test_downgrading_0004_removes_only_the_profile_tables(engine):
    upgrade(engine)
    with engine.begin() as connection:
        add_phase_3_data(connection)
        conversation = connection.execute(text("SELECT min(id) FROM conversations")).scalar()
        participant = connection.execute(text(
            "INSERT INTO participants (conversation_id, sender) VALUES (:conversation, 'Alex') RETURNING id"
        ), {"conversation": conversation}).scalar()
        connection.execute(text(
            "INSERT INTO profile_facts (conversation_id, participant_id, source, category, setting, statement, status) "
            "VALUES (:conversation, :participant, 'user_provided', 'background', 'general', 'Lives in Lisbon', 'active')"
        ), {"conversation": conversation, "participant": participant})
        before = table_hashes(connection, PHASE_3_DATA)

    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0003")

    with engine.connect() as connection:
        assert table_names(connection) == PHASE_3_TABLES
        assert table_hashes(connection, PHASE_3_DATA) == before
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0003"
    upgrade(engine)  # and up again
    with engine.begin() as connection:
        assert table_names(connection) == ALL_TABLES
        command.check(alembic_config(connection))
