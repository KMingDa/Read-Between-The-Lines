"""Queries for participants and their profile facts.

Neither table has a user_id. Callers pass a conversation_id they have already checked belongs to the
user (conversation_repository.get_conversation), so another user's rows are never reached. Nothing
here commits: the caller owns the transaction, and takes the user lock (lock_user) before any write.
Conditional writes report how many rows they changed, so a caller can tell a stale request apart.
Reads always load what is stored now (populate_existing), even into objects the session already
holds, so a read under the lock really is a second read.
"""

from collections.abc import Iterable
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.orm import Session

from app.domain.entities import Message
from app.infrastructure.models import ConversationMessage, Participant, ProfileFact

# A successor keeps these of its history; only CHANGEABLE fields may differ.
IDENTITY = ("conversation_id", "participant_id", "source", "metric")
CHANGEABLE = ("category", "setting", "statement", "data", "basis_message_count")


# ---------- participants ----------

def participants(db: Session, conversation_id: int) -> list[Participant]:
    return list(_load(db,
        select(Participant).where(Participant.conversation_id == conversation_id).order_by(Participant.id)
    ))


def get_participant(db: Session, conversation_id: int, participant_id: int) -> Participant | None:
    return _load(db,
        select(Participant).where(Participant.id == participant_id, Participant.conversation_id == conversation_id)
    ).first()


def add_participants(db: Session, conversation_id: int, senders: Iterable[str]) -> None:
    rows = [{"conversation_id": conversation_id, "sender": sender} for sender in senders]
    if rows:
        db.execute(insert(Participant), rows)


def set_self(db: Session, conversation_id: int, participant_id: int, is_self: bool) -> None:
    """Mark or unmark one participant as "You are". Marking first clears the current choice, in its
    own statement, so no statement ever sees two (uq_participants_one_self stays the backstop)."""
    if is_self:
        db.execute(
            update(Participant)
            .where(Participant.conversation_id == conversation_id, Participant.is_self, Participant.id != participant_id)
            .values(is_self=False)
        )
    db.execute(
        update(Participant)
        .where(Participant.id == participant_id, Participant.conversation_id == conversation_id)
        .values(is_self=is_self)
    )


def messages_for_measuring(db: Session, conversation_id: int, count: int) -> list[Message]:
    """Messages 0 .. count - 1 in export order: only what the measured facts read."""
    rows = db.execute(
        select(ConversationMessage.sent_at, ConversationMessage.sender, ConversationMessage.content)
        .where(ConversationMessage.conversation_id == conversation_id, ConversationMessage.position < count)
        .order_by(ConversationMessage.position)
    )
    return [Message(timestamp=sent_at, sender=sender, content=content) for sent_at, sender, content in rows]


def mark_measured(db: Session, conversation_id: int, message_count: int, method_version: int) -> None:
    """Record a refresh on every participant of the conversation, with or without facts."""
    db.execute(
        update(Participant)
        .where(Participant.conversation_id == conversation_id)
        .values(measured_message_count=message_count, measured_method_version=method_version)
    )


# ---------- facts ----------

def get_fact(db: Session, conversation_id: int, fact_id: int) -> ProfileFact | None:
    return _load(db,
        select(ProfileFact).where(ProfileFact.id == fact_id, ProfileFact.conversation_id == conversation_id)
    ).first()


def current_facts(db: Session, conversation_id: int, participant_id: int | None) -> list[ProfileFact]:
    """The active versions about one participant, or about the relationship (None), oldest first."""
    return list(_load(db,
        select(ProfileFact)
        .where(
            ProfileFact.conversation_id == conversation_id,
            _about(participant_id),
            ProfileFact.status == "active",
        )
        .order_by(ProfileFact.id)
    ))


def current_measured(db: Session, conversation_id: int) -> dict[tuple[int, str], ProfileFact]:
    """{(participant_id, metric): the active measured version}; uq_profile_facts_current_measure keeps it one."""
    facts = _load(db,
        select(ProfileFact).where(
            ProfileFact.conversation_id == conversation_id,
            ProfileFact.source == "chat_observed",
            ProfileFact.status == "active",
        )
    )
    return {(fact.participant_id, fact.metric): fact for fact in facts}


def with_history(db: Session, facts: list[ProfileFact]) -> set[int]:
    """The ids among these current versions that have older versions."""
    if not facts:
        return set()
    notes = [fact.id for fact in facts if fact.source == "user_provided"]
    found = set(db.scalars(select(ProfileFact.superseded_by_id).where(ProfileFact.superseded_by_id.in_(notes))))
    # A measured fact's history is every version of its participant and metric, including old lines.
    measured = {(fact.participant_id, fact.metric): fact.id for fact in facts if fact.source == "chat_observed"}
    if measured:
        versions = db.execute(
            select(ProfileFact.participant_id, ProfileFact.metric, func.count())
            .where(ProfileFact.conversation_id == facts[0].conversation_id, ProfileFact.source == "chat_observed")
            .group_by(ProfileFact.participant_id, ProfileFact.metric)
        )
        found |= {measured[(pid, metric)] for pid, metric, count in versions if count > 1 and (pid, metric) in measured}
    return found


def add_fact(db: Session, **fields: Any) -> ProfileFact:
    """Insert the first version of a new history (status active)."""
    fact = ProfileFact(status="active", **fields)
    db.add(fact)
    db.flush()
    return fact


def add_successor(db: Session, predecessor: ProfileFact, **changes: Any) -> ProfileFact:
    """Insert the next, current version of `predecessor`'s history (status active).

    It copies the predecessor's identity (conversation, participant or relationship, source and
    metric); only CHANGEABLE fields may differ. Anything else is a programming error, refused before
    anything is written. Linking the predecessor to it (supersede) is the caller's next step.
    """
    for field, value in changes.items():
        if field in IDENTITY:
            if value != getattr(predecessor, field):
                raise ValueError(f"A successor keeps the {field} of its history.")
        elif field not in CHANGEABLE:
            raise ValueError(f"Not a fact field: {field}.")
    fields = {field: changes.get(field, getattr(predecessor, field)) for field in CHANGEABLE}
    return add_fact(db, **{field: getattr(predecessor, field) for field in IDENTITY}, **fields)


def supersede(db: Session, conversation_id: int, old_id: int, new_id: int, *, current_status: str = "active") -> int:
    """Link a version to its successor, only while it is still `current_status`. Returns rows changed."""
    return db.execute(
        update(ProfileFact)
        .where(ProfileFact.id == old_id, ProfileFact.conversation_id == conversation_id,
               ProfileFact.status == current_status)
        .values(status="superseded", superseded_by_id=new_id, updated_at=func.now())
        .execution_options(synchronize_session=False)
    ).rowcount


def retire(db: Session, conversation_id: int, fact_id: int) -> int:
    """Retire an active measured version (no successor). Returns rows changed."""
    return db.execute(
        update(ProfileFact)
        .where(ProfileFact.id == fact_id, ProfileFact.conversation_id == conversation_id,
               ProfileFact.source == "chat_observed", ProfileFact.status == "active")
        .values(status="retired", updated_at=func.now())
        .execution_options(synchronize_session=False)
    ).rowcount


def confirm(db: Session, conversation_id: int, fact_id: int, *, data: dict[str, Any], basis_message_count: int) -> int:
    """Record that an active measured version still holds: its sample, basis and time. Returns rows changed."""
    return db.execute(
        update(ProfileFact)
        .where(ProfileFact.id == fact_id, ProfileFact.conversation_id == conversation_id,
               ProfileFact.source == "chat_observed", ProfileFact.status == "active")
        .values(data=data, basis_message_count=basis_message_count, updated_at=func.now())
        .execution_options(synchronize_session=False)
    ).rowcount


def delete_current_note(db: Session, conversation_id: int, fact_id: int) -> int:
    """Delete the current version of one of the user's own facts; the cascade removes its history."""
    return db.execute(
        delete(ProfileFact)
        .where(ProfileFact.id == fact_id, ProfileFact.conversation_id == conversation_id,
               ProfileFact.source == "user_provided", ProfileFact.status == "active")
        .execution_options(synchronize_session=False)
    ).rowcount


def history(db: Session, fact: ProfileFact) -> list[ProfileFact]:
    """Newest first. A note's history is its chain of versions; a measured fact's is every version
    of its participant and metric, including earlier lines that ended retired."""
    if fact.source == "chat_observed":
        return list(_load(db,
            select(ProfileFact)
            .where(ProfileFact.conversation_id == fact.conversation_id, ProfileFact.participant_id == fact.participant_id,
                   ProfileFact.source == "chat_observed", ProfileFact.metric == fact.metric)
            .order_by(ProfileFact.id.desc())
        ))
    notes = list(_load(db,
        select(ProfileFact).where(
            ProfileFact.conversation_id == fact.conversation_id, _about(fact.participant_id),
            ProfileFact.source == "user_provided",
        )
    ))
    by_id = {note.id: note for note in notes}
    predecessor = {note.superseded_by_id: note for note in notes if note.superseded_by_id is not None}
    newest = by_id[fact.id]
    while newest.superseded_by_id is not None:
        newest = by_id[newest.superseded_by_id]
    chain = [newest]
    while chain[-1].id in predecessor:
        chain.append(predecessor[chain[-1].id])
    return chain


def _load(db: Session, statement):
    """ORM rows as stored now, also refreshing objects the session already holds."""
    return db.scalars(statement, execution_options={"populate_existing": True})


def _about(participant_id: int | None):
    return ProfileFact.participant_id.is_(None) if participant_id is None else ProfileFact.participant_id == participant_id
