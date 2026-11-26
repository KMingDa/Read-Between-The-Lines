"""SQLite's write lock in lock_user (BEGIN IMMEDIATE), and how a busy lock is answered.

SQLite only: on PostgreSQL, lock_user is a row lock, covered by test_import_concurrency.py and the
profile race tests. File-based SQLite, so each session has its own connection, as on a server."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, wait

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.infrastructure import conversation_repository, database
from app.infrastructure.models import User


def add_user(engine) -> int:
    with Session(engine) as db:
        user = User(email="alice@example.com", username="alice", password_hash="$argon2id$x")
        db.add(user)
        db.commit()
        return user.id


def username(engine) -> str:
    with Session(engine) as db:
        return db.scalar(select(User.username))


def test_a_second_writer_waits_at_the_lock_then_reads_what_the_first_committed(sqlite_file):
    engine = sqlite_file()
    user = add_user(engine)
    locked, release = threading.Event(), threading.Event()

    def first():
        with Session(engine) as db:
            conversation_repository.lock_user(db, user)
            locked.set()
            assert release.wait(10)
            db.execute(update(User).where(User.id == user).values(username="first"))
            db.commit()

    def second():
        with Session(engine) as db:
            conversation_repository.lock_user(db, user)
            return db.scalar(select(User.username).where(User.id == user))

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(first)
        assert locked.wait(10)
        waiter = pool.submit(second)
        assert waiter in wait([waiter], timeout=0.5).not_done  # blocked while the first holds the lock
        release.set()
        holder.result(10)
        assert waiter.result(10) == "first"


def test_a_lock_that_stays_taken_answers_409_and_the_session_still_works(sqlite_file):
    engine = sqlite_file(timeout=0.1)
    user = add_user(engine)
    other = sqlite3.connect(engine.url.database, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")  # another connection holds the write lock
    try:
        with Session(engine) as db:
            with pytest.raises(ConflictError) as raised:
                conversation_repository.lock_user(db, user)
            assert raised.value.message == database.BUSY
            db.rollback()
            other.execute("ROLLBACK")
            conversation_repository.lock_user(db, user)  # free again
            db.execute(update(User).where(User.id == user).values(username="after"))
            database.commit(db)
    finally:
        other.close()

    assert username(engine) == "after"


def test_a_commit_that_stays_busy_rolls_back_and_answers_409(sqlite_file):
    engine = sqlite_file(timeout=0.1)
    user = add_user(engine)
    reader = sqlite3.connect(engine.url.database, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM users").fetchall()  # its read lock keeps the COMMIT from writing
    try:
        with Session(engine) as db:
            conversation_repository.lock_user(db, user)
            db.execute(update(User).where(User.id == user).values(username="never"))
            with pytest.raises(ConflictError, match="Try again"):
                database.commit(db)
            assert not db.connection().connection.dbapi_connection.in_transaction
    finally:
        reader.execute("COMMIT")
        reader.close()

    assert username(engine) == "alice"  # nothing of the failed transaction was written


def test_other_database_errors_at_commit_are_not_turned_into_409(sqlite_file, monkeypatch):
    engine = sqlite_file()
    user = add_user(engine)
    def failing_commit():
        raise OperationalError("COMMIT", None, sqlite3.OperationalError("disk I/O error"))

    with Session(engine) as db:
        conversation_repository.lock_user(db, user)
        db.execute(update(User).where(User.id == user).values(username="never"))
        monkeypatch.setattr(db, "commit", failing_commit)
        with pytest.raises(OperationalError, match="disk I/O error"):
            database.commit(db)
    assert username(engine) == "alice"  # rolled back all the same


def test_the_busy_check_covers_busy_snapshot_and_nothing_else(tmp_path):
    # SQLITE_BUSY_SNAPSHOT only happens in WAL mode, which the app never turns on; its primary
    # code is still SQLITE_BUSY.
    path = tmp_path / "wal.db"
    writer = sqlite3.connect(path, isolation_level=None)
    reader = sqlite3.connect(path, isolation_level=None, timeout=0.1)
    try:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("CREATE TABLE t (v INTEGER)")
        writer.execute("INSERT INTO t VALUES (1)")
        reader.execute("BEGIN")
        reader.execute("SELECT v FROM t").fetchall()  # the reader's snapshot
        writer.execute("UPDATE t SET v = 2")  # someone else commits after it
        with pytest.raises(sqlite3.OperationalError) as snapshot:
            reader.execute("UPDATE t SET v = 3")
        reader.execute("ROLLBACK")
        with pytest.raises(sqlite3.OperationalError) as missing:
            reader.execute("SELECT * FROM no_such_table")
    finally:
        reader.close()
        writer.close()

    assert snapshot.value.sqlite_errorname == "SQLITE_BUSY_SNAPSHOT"
    assert database.is_busy(OperationalError("UPDATE", None, snapshot.value))
    assert not database.is_busy(OperationalError("SELECT", None, missing.value))
    assert not database.is_busy(OperationalError("SELECT", None, Exception("PostgreSQL-style error")))


def test_lock_user_on_the_shared_in_memory_connection_does_not_begin_twice(db_session_factory):
    # The in-memory test database gives every session the same connection (StaticPool).
    with db_session_factory() as db:
        user = User(email="alice@example.com", username="alice", password_hash="$argon2id$x")
        db.add(user)
        db.commit()
        user_id = user.id

    with db_session_factory() as first, db_session_factory() as second:
        conversation_repository.lock_user(first, user_id)
        conversation_repository.lock_user(second, user_id)  # no "cannot start a transaction within a transaction"
