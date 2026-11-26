"""SQLAlchemy engine and session factory, created on first use, and the answer to a busy SQLite lock."""

import sqlite3
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.exceptions import ConflictError

# SQLite (the tests' database) has one write lock for the whole file. A write that waited for it
# for the whole busy timeout (5 s by default) gets this 409 answer; PostgreSQL waits instead.
BUSY = "Another change is still being saved. Try again in a moment."


@lru_cache
def get_engine() -> Engine:
    return create_engine(
        get_settings().database_url,
        pool_pre_ping=True,
        hide_parameters=True,  # keep emails and password hashes out of error text and logs
    )


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), autoflush=False)


def is_busy(error: OperationalError) -> bool:
    """True when SQLite's lock stayed taken for the whole busy timeout: SQLITE_BUSY, or an extended
    form of it such as SQLITE_BUSY_SNAPSHOT (WAL mode only, which this app never turns on)."""
    code = getattr(error.orig, "sqlite_errorcode", None)
    return isinstance(error.orig, sqlite3.Error) and code is not None and code & 0xFF == sqlite3.SQLITE_BUSY


def commit(db: Session) -> None:
    """Commit. When SQLite stays busy, roll back so nothing is written, and raise ConflictError (409).

    A COMMIT that fails this way leaves the transaction open; the rollback discards all of it.
    """
    try:
        db.commit()
    except OperationalError as error:
        db.rollback()
        if is_busy(error):
            raise ConflictError(BUSY) from None
        raise
