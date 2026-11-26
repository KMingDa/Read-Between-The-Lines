"""Profiles: participants with the saved "You are", the user's own notes, and measured chat facts.

Every write takes the user lock (conversation_repository.lock_user, shared with imports and
deletions) and then reads again whatever its decision depends on, so writes by the same user run one
at a time. Conditional writes and the database's unique rules stay as backstops for a writer that
skipped the lock: the service then rolls back and answers 409, or returns the current state.

- Notes (user_provided): add; edit, which inserts a new current version and keeps the old one;
  delete, which removes the whole history. Only the current version can be edited or deleted.
- Measured facts (chat_observed, app.domain.chat_facts): read-only. A refresh computes them without
  the lock, then writes under it: a new version only when (method, value) changes, retired when a
  metric stops qualifying, and every participant's markers set to what the refresh covered.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, InvalidInputError, NotFoundError
from app.domain import chat_facts
from app.infrastructure import conversation_repository, database, profile_repository
from app.infrastructure.models import Conversation, Participant, ProfileFact

NOT_FOUND = "Conversation not found."  # the same answer as conversation_service.NOT_FOUND
PARTICIPANT_NOT_FOUND = "Participant not found."
FACT_NOT_FOUND = "Note not found."
FACT_CHANGED = "This note was changed or deleted since it was loaded. Reload to see the current version."
MEASURED_READ_ONLY = "Measured facts are calculated from the chat; they can't be edited or deleted."
SELF_CHANGED = "Your choice was changed at the same time. Reload."
# shortcut: an application heuristic. A sender name over this many bytes of UTF-8 is treated as
# malformed for profile creation, without knowing whether it is a misparsed line or a real name:
# it is still listed, but gets no participant record (id None), so no profile. The limit keeps
# names within PostgreSQL's unique index on (conversation_id, sender), at most 2,704 bytes per
# entry; key the records by a hash of the name if real names ever need more.
MAX_PARTICIPANT_NAME_BYTES = 2000


@dataclass(frozen=True, slots=True)
class ParticipantView:
    id: int | None  # None: no record or profile; the name is over the limit, treated as malformed
    name: str
    message_count: int  # this sender's messages; system messages have no sender
    is_self: bool


@dataclass(frozen=True, slots=True)
class FactView:
    id: int
    participant_id: int | None  # None: about the relationship
    source: str
    category: str
    setting: str
    statement: str
    status: str
    metric: str | None  # measured facts only, like the next four
    method: int | None
    value: int | None
    sample: dict[str, Any] | None
    basis_message_count: int | None
    created_at: datetime
    updated_at: datetime
    has_history: bool  # older versions exist


@dataclass(frozen=True, slots=True)
class MeasurementStatus:
    message_count: int  # the conversation's messages now
    measured_message_count: int | None  # what the measured facts cover; None until every participant was measured
    method: int  # the current method version
    out_of_date: bool


@dataclass(frozen=True, slots=True)
class ProfileView:
    conversation: Conversation
    participant: ParticipantView | None  # None: the relationship profile
    participants: list[ParticipantView]
    measurement: MeasurementStatus
    measured: list[FactView]  # current measured facts, in chat_facts.METRICS order (participants only)
    notes: list[FactView]  # current notes, newest first


# ---------- participants ----------

def list_participants(db: Session, user_id: int, conversation: Conversation) -> list[ParticipantView]:
    """Every sender of the conversation, most messages first. Creates the records of senders that
    have none yet (a new conversation, or new senders appended), under the user lock."""
    counts = conversation_repository.get_participants(db, user_id, conversation.id)
    rows = {p.sender: p for p in profile_repository.participants(db, conversation.id)}
    if any(_has_record(sender) and sender not in rows for sender, _ in counts):
        conversation_repository.lock_user(db, user_id)
        conversation = _owned(db, user_id, conversation.id)  # it may have been deleted or grown meanwhile
        try:
            _add_missing_participants(db, user_id, conversation.id)
            _commit(db)
        except IntegrityError:
            db.rollback()  # backstop: another request created them without the lock
            _owned(db, user_id, conversation.id)
        counts = conversation_repository.get_participants(db, user_id, conversation.id)
        rows = {p.sender: p for p in profile_repository.participants(db, conversation.id)}
        if any(_has_record(sender) and sender not in rows for sender, _ in counts):
            raise RuntimeError("Participant records could not be created.")
    return [
        ParticipantView(rows[name].id, name, count, rows[name].is_self) if name in rows
        else ParticipantView(None, name, count, False)
        for name, count in counts
    ]


def set_self(db: Session, user_id: int, conversation_id: int, participant_id: int, is_self: bool) -> list[ParticipantView]:
    """Mark a participant as "You are" (clearing the previous choice), or unmark them."""
    conversation_repository.lock_user(db, user_id)
    conversation = _owned(db, user_id, conversation_id)
    if profile_repository.get_participant(db, conversation.id, participant_id) is None:
        raise NotFoundError(PARTICIPANT_NOT_FOUND)
    try:
        profile_repository.set_self(db, conversation.id, participant_id, is_self)
        db.flush()
    except IntegrityError:
        # Backstop (uq_participants_one_self): another choice committed without the lock.
        db.rollback()
        chosen = [p.id for p in profile_repository.participants(db, conversation.id) if p.is_self]
        if chosen and chosen != [participant_id]:
            raise ConflictError(SELF_CHANGED) from None
        raise
    participants = list_participants(db, user_id, conversation)  # as this change leaves them
    _commit(db)
    return participants


# ---------- profiles ----------

def get_profile(db: Session, user_id: int, conversation_id: int, participant_id: int | None = None) -> ProfileView:
    """A participant's profile, or the relationship profile (participant_id None)."""
    conversation = _owned(db, user_id, conversation_id)
    participants = list_participants(db, user_id, conversation)
    participant = None
    if participant_id is not None:
        participant = next((p for p in participants if p.id == participant_id), None)
        if participant is None:
            raise NotFoundError(PARTICIPANT_NOT_FOUND)
    facts = profile_repository.current_facts(db, conversation.id, participant_id)
    histories = profile_repository.with_history(db, facts)
    measured = sorted(
        (fact for fact in facts if fact.source == "chat_observed"), key=lambda fact: chat_facts.METRICS.index(fact.metric)
    )
    notes = sorted((fact for fact in facts if fact.source == "user_provided"), key=lambda fact: -fact.id)
    return ProfileView(
        conversation=conversation,
        participant=participant,
        participants=participants,
        measurement=_status(conversation, profile_repository.participants(db, conversation.id)),
        measured=[_view(fact, fact.id in histories) for fact in measured],
        notes=[_view(fact, fact.id in histories) for fact in notes],
    )


def fact_history(db: Session, user_id: int, conversation_id: int, fact_id: int) -> list[FactView]:
    """Every version of a fact's history, newest first."""
    conversation = _owned(db, user_id, conversation_id)
    fact = profile_repository.get_fact(db, conversation.id, fact_id)
    if fact is None:
        raise NotFoundError(FACT_NOT_FOUND)
    versions = profile_repository.history(db, fact)
    return [_view(version, len(versions) > 1) for version in versions]


# ---------- notes ----------

def add_note(
    db: Session, user_id: int, conversation_id: int, participant_id: int | None, *, category: str, setting: str,
    statement: str,
) -> FactView:
    """A new note about a participant, or about the relationship (participant_id None)."""
    conversation_repository.lock_user(db, user_id)
    conversation = _owned(db, user_id, conversation_id)
    if participant_id is not None and profile_repository.get_participant(db, conversation.id, participant_id) is None:
        raise NotFoundError(PARTICIPANT_NOT_FOUND)
    fact = profile_repository.add_fact(
        db, conversation_id=conversation.id, participant_id=participant_id, source="user_provided",
        category=category, setting=setting, statement=statement,
    )
    db.refresh(fact)  # created_at and updated_at, from the database
    view = _view(fact, has_history=False)
    _commit(db)
    return view


def edit_note(db: Session, user_id: int, conversation_id: int, fact_id: int, changes: dict[str, str]) -> FactView:
    """Replace the current version of a note with a new one that has `changes` (statement, category,
    setting). The old version is kept as history. An edit that changes nothing writes nothing."""
    conversation_repository.lock_user(db, user_id)
    conversation = _owned(db, user_id, conversation_id)
    fact = _current_note(db, conversation.id, fact_id)
    changed = {field: value for field, value in changes.items() if value != getattr(fact, field)}
    if not changed:
        view = _view(fact, fact.id in profile_repository.with_history(db, [fact]))
        db.rollback()  # nothing to write; frees the lock
        return view
    successor = profile_repository.add_successor(db, fact, **changed)
    # Backstop: only a version that is still active can be replaced, or the new one is rolled back too.
    if profile_repository.supersede(db, conversation.id, fact.id, successor.id) != 1:
        db.rollback()
        raise ConflictError(FACT_CHANGED)
    db.refresh(successor)
    view = _view(successor, has_history=True)
    _commit(db)
    return view


def delete_note(db: Session, user_id: int, conversation_id: int, fact_id: int) -> None:
    """Delete the current version of a note and, by the cascade, its whole history."""
    conversation_repository.lock_user(db, user_id)
    conversation = _owned(db, user_id, conversation_id)
    if profile_repository.delete_current_note(db, conversation.id, fact_id) == 1:
        database.commit(db)
        return
    fact = profile_repository.get_fact(db, conversation.id, fact_id)
    measured = fact is not None and fact.source == "chat_observed"
    db.rollback()
    raise InvalidInputError(MEASURED_READ_ONLY) if measured else ConflictError(FACT_CHANGED)


# ---------- measured facts ----------

def refresh_measured(db: Session, user_id: int, conversation_id: int) -> MeasurementStatus:
    """Recalculate the measured facts from the conversation's messages.

    The messages are read and measured without the lock: stored messages never change, only grow.
    Under the lock it writes what changed for messages 0 .. n-1, unless a parallel refresh already
    covered n. Messages appended meanwhile leave it out of date, for the next refresh.
    """
    conversation = _owned(db, user_id, conversation_id)
    covered = conversation.message_count
    measured = chat_facts.measure(profile_repository.messages_for_measuring(db, conversation.id, covered))
    method = chat_facts.METHOD_VERSION

    conversation_repository.lock_user(db, user_id)
    conversation = _owned(db, user_id, conversation_id)  # 404 when it was deleted meanwhile
    try:
        _add_missing_participants(db, user_id, conversation.id)
        participants = profile_repository.participants(db, conversation.id)
        if all(p.measured_method_version == method and (p.measured_message_count or 0) >= covered for p in participants):
            status = _status(conversation, participants)
            db.rollback()  # a parallel refresh got here first; nothing to write
            return status
        current = profile_repository.current_measured(db, conversation.id)
        for participant in participants:
            for metric in chat_facts.METRICS:
                _apply(db, participant, metric, measured.get(participant.sender, {}).get(metric),
                       current.get((participant.id, metric)), covered, method)
        profile_repository.mark_measured(db, conversation.id, covered, method)
        db.flush()
    except (IntegrityError, _Stale):
        # Backstop (one current value per metric, conditional writes): a refresh that skipped the
        # lock wrote first. Nothing of this one is kept; the answer is the state that refresh left.
        db.rollback()
        conversation = _owned(db, user_id, conversation_id)
        list_participants(db, user_id, conversation)  # the records this refresh created went with it
        return _status(conversation, profile_repository.participants(db, conversation.id))
    status = _status(conversation, participants, after=(covered, method))
    _commit(db)
    return status


class _Stale(Exception):
    """A conditional write changed no row: something else changed the fact meanwhile."""


def _apply(
    db: Session, participant: Participant, metric: str, measurement: chat_facts.Measurement | None,
    current: ProfileFact | None, covered: int, method: int,
) -> None:
    """Bring one participant's metric up to date with `measurement` (None: it does not qualify)."""
    conversation_id = participant.conversation_id
    if measurement is None:
        if current is not None and profile_repository.retire(db, conversation_id, current.id) != 1:
            raise _Stale  # no longer qualifies: retired, without a successor
        return
    data = {"method": method, "value": measurement.value, "sample": measurement.sample}
    if current is None:  # never measured, or its last version was retired: a new history line
        profile_repository.add_fact(
            db, conversation_id=conversation_id, participant_id=participant.id, source="chat_observed",
            category=chat_facts.CATEGORY, setting=chat_facts.SETTING, statement=measurement.statement,
            metric=metric, data=data, basis_message_count=covered,
        )
    elif (current.data["method"], current.data["value"]) == (method, measurement.value):
        # Unchanged: no new version; it now says "last confirmed" for this sample and basis.
        if profile_repository.confirm(db, conversation_id, current.id, data=data, basis_message_count=covered) != 1:
            raise _Stale
    else:
        # Changed: retire the old version first, so one current value holds at every step, then
        # insert the new one and link the old one to it.
        if profile_repository.retire(db, conversation_id, current.id) != 1:
            raise _Stale
        successor = profile_repository.add_successor(
            db, current, statement=measurement.statement, data=data, basis_message_count=covered
        )
        if profile_repository.supersede(db, conversation_id, current.id, successor.id, current_status="retired") != 1:
            raise _Stale


# ---------- helpers ----------

def _owned(db: Session, user_id: int, conversation_id: int) -> Conversation:
    conversation = conversation_repository.get_conversation(db, user_id, conversation_id)
    if conversation is None:
        raise NotFoundError(NOT_FOUND)  # also for another user's conversation: existence is not revealed
    return conversation


def _has_record(sender: str) -> bool:
    return len(sender.encode("utf-8")) <= MAX_PARTICIPANT_NAME_BYTES


def _add_missing_participants(db: Session, user_id: int, conversation_id: int) -> None:
    """Under the lock: records for the senders that have none yet."""
    existing = {p.sender for p in profile_repository.participants(db, conversation_id)}
    senders = conversation_repository.get_participants(db, user_id, conversation_id)
    profile_repository.add_participants(
        db, conversation_id, [sender for sender, _ in senders if _has_record(sender) and sender not in existing]
    )


def _current_note(db: Session, conversation_id: int, fact_id: int) -> ProfileFact:
    fact = profile_repository.get_fact(db, conversation_id, fact_id)
    if fact is None:
        raise ConflictError(FACT_CHANGED)  # deleted meanwhile, or never in this conversation
    if fact.source != "user_provided":
        raise InvalidInputError(MEASURED_READ_ONLY)
    if fact.status != "active":
        raise ConflictError(FACT_CHANGED)  # edited meanwhile: an older version
    return fact


def _status(
    conversation: Conversation, participants: list[Participant], *, after: tuple[int, int] | None = None
) -> MeasurementStatus:
    """How current the measured facts are. `after`: (covered, method) a refresh is about to commit."""
    markers = [after if after else (p.measured_message_count, p.measured_method_version) for p in participants]
    method = chat_facts.METHOD_VERSION
    stale = any(count is None or count < conversation.message_count or version != method for count, version in markers)
    covered = None if any(count is None for count, _ in markers) or not markers else min(c for c, _ in markers)
    return MeasurementStatus(
        message_count=conversation.message_count, measured_message_count=covered, method=method, out_of_date=stale
    )


def _view(fact: ProfileFact, has_history: bool) -> FactView:
    data = fact.data or {}
    return FactView(
        id=fact.id,
        participant_id=fact.participant_id,
        source=fact.source,
        category=fact.category,
        setting=fact.setting,
        statement=fact.statement,
        status=fact.status,
        metric=fact.metric,
        method=data.get("method"),
        value=data.get("value"),
        sample=data.get("sample"),
        basis_message_count=fact.basis_message_count,
        created_at=fact.created_at,
        updated_at=fact.updated_at,
        has_history=has_history,
    )


def _commit(db: Session) -> None:
    """Commit (409 when SQLite stays busy) without expiring what was loaded: answers are built from it."""
    db.expire_on_commit = False
    try:
        database.commit(db)
    finally:
        db.expire_on_commit = True
