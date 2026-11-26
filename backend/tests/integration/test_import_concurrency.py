"""Concurrent imports and deletions on the PostgreSQL test service (`pytest -m postgres`): the user
lock serialises them, and the guarded message_count UPDATE catches a writer that skips the lock.
PostgreSQL only: these tests watch a request wait for the row lock in pg_stat_activity, and SQLite's
lock (BEGIN IMMEDIATE, see test_sqlite_locking.py) is one lock for the whole database."""

import itertools
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

from app.core.exceptions import ConflictError
from app.domain import continuity
from app.infrastructure.models import Conversation, ConversationMessage, ImportBatch, User
from app.services import conversation_service

pytestmark = pytest.mark.postgres

FILENAME = "WhatsApp Chat with Alex.txt"


def line(minute, sender, text_=None):
    hour, minute_of_hour = divmod(minute, 60)
    return f"10/10/2026, {hour:02d}:{minute_of_hour:02d} - {sender}: {text_ or f'message {minute}'}\n"


def chat(start, stop, *extra):
    return "".join(line(i, ("Alex", "Sam")[i % 2]) for i in range(start, stop)) + "".join(extra)


@pytest.fixture
def engine(migrated_postgres):
    return migrated_postgres


@pytest.fixture
def sessions(engine):
    return sessionmaker(bind=engine, autoflush=False)


@pytest.fixture
def user(sessions):
    with sessions() as db:
        user = User(email="alice@example.com", username="alice", password_hash="$argon2id$x")
        db.add(user)
        db.commit()
        return user.id


def run(sessions, user_id, text_, **fields):
    with sessions() as db:
        return conversation_service.import_whatsapp_export(
            db, user_id=user_id, filename=FILENAME, data=text_.encode(), **fields
        )


def delete(sessions, user_id, conversation_id):
    with sessions() as db:
        conversation_service.delete_conversation(db, user_id, conversation_id)


class Pause:
    """After arm(), the next import to decide holds the user lock until release is set."""

    def __init__(self):
        self.inside, self.release = threading.Event(), threading.Event()
        self._calls = None

    def arm(self):
        self._calls = itertools.count()

    def __call__(self, real_decide, *args, **kwargs):
        decision = real_decide(*args, **kwargs)
        if self._calls is not None and next(self._calls) == 0:
            self.inside.set()
            assert self.release.wait(15), "never released"
        return decision


@pytest.fixture
def first_decision_waits(monkeypatch):
    pause = Pause()
    real_decide = continuity.decide
    monkeypatch.setattr(continuity, "decide", lambda *args, **kwargs: pause(real_decide, *args, **kwargs))
    return pause


def wait_until_a_request_waits_for_a_lock(engine):
    with engine.connect() as connection:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if connection.execute(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )).scalar():
                return
            time.sleep(0.05)
    pytest.fail("the second request never waited for the user lock")


def positions(sessions, conversation_id):
    with sessions() as db:
        return list(db.scalars(
            select(ConversationMessage.position).where(ConversationMessage.conversation_id == conversation_id)
            .order_by(ConversationMessage.position)
        ))


def table_count(sessions, model, *conditions):
    with sessions() as db:
        return db.scalar(select(func.count()).select_from(model).where(*conditions))


def test_a_second_import_waits_for_the_first_and_decides_on_what_it_wrote(sessions, engine, user, first_decision_waits):
    conversation_id = run(sessions, user, chat(0, 30)).conversation.id
    first_decision_waits.arm()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run, sessions, user, chat(0, 33))
        assert first_decision_waits.inside.wait(15)
        second = pool.submit(run, sessions, user, chat(0, 35))
        wait_until_a_request_waits_for_a_lock(engine)
        assert not second.done()
        first_decision_waits.release.set()
        first, second = first.result(15), second.result(15)

    # Without the lock the second would have decided on 30 stored messages and appended 5.
    assert [(r.status, r.counts.safe) for r in (first, second)] == [("appended", 3), ("appended", 2)]
    assert positions(sessions, conversation_id) == list(range(35))
    assert second.conversation.message_count == 35


def test_a_deletion_waits_for_a_running_append_then_removes_everything(sessions, engine, user, first_decision_waits):
    conversation_id = run(sessions, user, chat(0, 30)).conversation.id
    first_decision_waits.arm()

    with ThreadPoolExecutor(max_workers=2) as pool:
        appending = pool.submit(run, sessions, user, chat(0, 33))
        assert first_decision_waits.inside.wait(15)
        deleting = pool.submit(delete, sessions, user, conversation_id)
        wait_until_a_request_waits_for_a_lock(engine)
        first_decision_waits.release.set()
        assert appending.result(15).status == "appended"
        deleting.result(15)  # no error

    assert table_count(sessions, Conversation) == 0
    assert table_count(sessions, ConversationMessage) == 0
    assert table_count(sessions, ImportBatch) == 0  # created and appended rows went with it


def test_a_deletion_during_a_question_waits_until_the_question_is_recorded(sessions, engine, user, first_decision_waits):
    conversation_id = run(sessions, user, chat(0, 29, line(29, "Sam", "ok"))).conversation.id
    newer = chat(0, 29, line(29, "Sam", "ok"), line(29, "Sam", "ok"), line(30, "Alex"))
    first_decision_waits.arm()

    with ThreadPoolExecutor(max_workers=2) as pool:
        asking = pool.submit(run, sessions, user, newer)
        assert first_decision_waits.inside.wait(15)
        deleting = pool.submit(delete, sessions, user, conversation_id)
        wait_until_a_request_waits_for_a_lock(engine)
        first_decision_waits.release.set()
        answer = asking.result(15)  # no foreign-key error: the conversation still existed when recorded
        deleting.result(15)

    assert (answer.status, answer.reason, answer.conversation.id) == ("needs_confirmation", "identical_looking", conversation_id)
    assert table_count(sessions, ImportBatch) == 0  # the question went with the conversation
    assert table_count(sessions, Conversation) == 0


def test_a_writer_that_skips_the_lock_is_caught_by_the_guarded_update(sessions, engine, user, first_decision_waits):
    conversation_id = run(sessions, user, chat(0, 30)).conversation.id
    first_decision_waits.arm()

    with ThreadPoolExecutor(max_workers=1) as pool:
        appending = pool.submit(run, sessions, user, chat(0, 33))
        assert first_decision_waits.inside.wait(15)
        with engine.begin() as connection:  # not through the service, so without the user lock
            connection.execute(text(
                "INSERT INTO messages (conversation_id, position, sent_at, sender, content) "
                "VALUES (:id, 30, '2026-10-10 00:30', 'Alex', 'written elsewhere')"
            ), {"id": conversation_id})
            connection.execute(text("UPDATE conversations SET message_count = 31 WHERE id = :id"), {"id": conversation_id})
        first_decision_waits.release.set()
        with pytest.raises(ConflictError, match="changed"):
            appending.result(15)

    assert positions(sessions, conversation_id) == list(range(31))  # none of the import's messages
    with sessions() as db:
        statuses = db.execute(select(ImportBatch.status, ImportBatch.reason).order_by(ImportBatch.id)).all()
    assert [tuple(s) for s in statuses] == [("created", None), ("rejected", "situation_changed")]


def test_many_simultaneous_imports_keep_the_positions_contiguous(sessions, user):
    conversation_id = run(sessions, user, chat(0, 30)).conversation.id
    exports = [chat(0, 30 + n) for n in (4, 1, 3, 2, 6, 5)]

    with ThreadPoolExecutor(max_workers=len(exports)) as pool:
        results = list(pool.map(lambda export: run(sessions, user, export), exports))

    assert {r.status for r in results} <= {"appended", "unchanged"}
    with sessions() as db:
        stored = db.execute(
            select(ConversationMessage.position, ConversationMessage.content)
            .where(ConversationMessage.conversation_id == conversation_id).order_by(ConversationMessage.position)
        ).all()
        count = db.scalar(select(Conversation.message_count).where(Conversation.id == conversation_id))
    assert [tuple(row) for row in stored] == [(i, f"message {i}") for i in range(36)]
    assert count == 36
