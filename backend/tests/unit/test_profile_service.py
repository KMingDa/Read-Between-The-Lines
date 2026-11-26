"""Profiles through the service layer (SQLite): participants and "You are", the note lifecycle, and
measured facts with their versions. The race tests are in tests/integration/test_profile_api.py."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ConflictError, InvalidInputError, NotFoundError
from app.domain import chat_facts
from app.domain.entities import Message, ParsedChat
from app.infrastructure import conversation_repository, profile_repository
from app.infrastructure.models import Conversation, Participant, ProfileFact, User
from app.services import conversation_service, profile_service

START = datetime(2026, 10, 13, 9, 0)


def add_user(db, email="alice@example.com") -> int:
    user = User(email=email, username=email.split("@")[0], password_hash="$argon2id$x")
    db.add(user)
    db.commit()
    return user.id


def day(n: int, alex="x" * 10, sam="y" * 20, extra=()) -> list[Message]:
    """Day n: Alex writes, Sam answers 2 minutes later, Alex again 3 minutes after that."""
    t = START + timedelta(days=n)
    return [Message(t, "Alex", alex), Message(t + timedelta(minutes=2), "Sam", sam),
            Message(t + timedelta(minutes=5), "Alex", alex[:5]), *extra]


def days(first: int, last: int, **kwargs) -> list[Message]:
    return [message for n in range(first, last) for message in day(n, **kwargs)]


def add_chat(db, user_id, messages, content_hash="a" * 64) -> int:
    chat = ParsedChat(tuple(messages), "day_first", False, 0, ())
    conversation = conversation_repository.add_conversation(
        db, user_id=user_id, title="Alex & Sam", original_filename="chat.txt", content_hash=content_hash, chat=chat
    )
    db.commit()
    return conversation.id


def append(db, conversation_id, messages) -> None:
    conversation = db.get(Conversation, conversation_id)
    assert conversation_repository.append_messages(db, conversation, messages)
    db.commit()


def participant_id(db, conversation_id, sender) -> int:
    return db.scalar(select(Participant.id).where(Participant.conversation_id == conversation_id, Participant.sender == sender))


def measured(db, conversation_id, sender, metric, status="active") -> ProfileFact | None:
    return db.scalars(select(ProfileFact).where(
        ProfileFact.conversation_id == conversation_id, ProfileFact.metric == metric, ProfileFact.status == status,
        ProfileFact.participant_id == participant_id(db, conversation_id, sender),
    )).first()


def count_facts(db, *conditions) -> int:
    return db.scalar(select(func.count()).select_from(ProfileFact).where(*conditions))


def note(db, user, conversation_id, participant=None, statement="Dislikes texting", **fields):
    values = {"category": "communication_preference", "setting": "online", "statement": statement} | fields
    return profile_service.add_note(db, user, conversation_id, participant, **values)


@pytest.fixture
def user(db):
    return add_user(db)


@pytest.fixture
def rich(db, user):
    """A conversation where Alex and Sam qualify for all four metrics (12 days)."""
    return add_chat(db, user, days(0, 12))


# ---------- participants and "You are" ----------

def test_participant_records_are_created_once_with_the_most_active_first(db, user, rich):
    first = profile_service.list_participants(db, user, db.get(Conversation, rich))
    second = profile_service.list_participants(db, user, db.get(Conversation, rich))

    assert [(p.name, p.message_count, p.is_self) for p in first] == [("Alex", 24, False), ("Sam", 12, False)]
    assert second == first
    assert db.scalar(select(func.count()).select_from(Participant)) == 2


def test_a_new_sender_from_an_append_gets_a_record_and_makes_the_facts_out_of_date(db, user, rich):
    profile_service.refresh_measured(db, user, rich)
    append(db, rich, [Message(START + timedelta(days=20), "Kim", "hello")])

    profile = profile_service.get_profile(db, user, rich)

    assert [p.name for p in profile.participants] == ["Alex", "Sam", "Kim"]
    assert profile.measurement.out_of_date


def test_every_sender_is_listed_but_only_names_of_up_to_2000_utf8_bytes_get_a_record(db, user, monkeypatch):
    longest, emoji = "x" * 2000, chr(0x1F600) * 500  # 2,000 bytes each: the longest names with a record
    accented, over = "é" * 1000 + "x", "x" * 2001  # 2,001 bytes: no record, though `accented` has 1,001 characters
    senders = {"Alex": 5, longest: 4, emoji: 3, accented: 2, over: 1}
    conversation = add_chat(db, user, [Message(START, sender, "hi") for sender, n in senders.items() for _ in range(n)])
    locks, real_lock = [], conversation_repository.lock_user
    monkeypatch.setattr(conversation_repository, "lock_user", lambda db, user_id: locks.append(real_lock(db, user_id)))

    listed = profile_service.list_participants(db, user, db.get(Conversation, conversation))

    assert [(p.name, p.message_count, p.id is None, p.is_self) for p in listed] == [
        ("Alex", 5, False, False), (longest, 4, False, False), (emoji, 3, False, False),
        (accented, 2, True, False), (over, 1, True, False),
    ]
    assert sorted(db.scalars(select(Participant.sender))) == sorted(["Alex", longest, emoji])
    assert profile_service.list_participants(db, user, db.get(Conversation, conversation)) == listed
    assert len(locks) == 1  # reading again writes nothing, so takes no lock


def test_you_are_is_saved_switched_and_cleared_per_conversation(db, user, rich):
    other = add_chat(db, user, days(0, 2), content_hash="b" * 64)
    profile_service.list_participants(db, user, db.get(Conversation, other))
    profile_service.list_participants(db, user, db.get(Conversation, rich))
    alex, sam = participant_id(db, rich, "Alex"), participant_id(db, rich, "Sam")
    profile_service.set_self(db, user, other, participant_id(db, other, "Alex"), True)

    assert [p.is_self for p in profile_service.set_self(db, user, rich, alex, True)] == [True, False]
    assert [p.is_self for p in profile_service.set_self(db, user, rich, sam, True)] == [False, True]
    assert [p.is_self for p in profile_service.set_self(db, user, rich, alex, False)] == [False, True]  # Alex was not it
    assert [p.is_self for p in profile_service.set_self(db, user, rich, sam, False)] == [False, False]
    assert db.scalar(select(Participant.is_self).where(Participant.id == participant_id(db, other, "Alex")))


def test_you_are_cannot_name_a_participant_of_another_conversation_or_user(db, user, rich):
    bob = add_user(db, "bob@example.com")
    bobs = add_chat(db, bob, days(0, 2))
    profile_service.list_participants(db, bob, db.get(Conversation, bobs))
    profile_service.list_participants(db, user, db.get(Conversation, rich))

    with pytest.raises(NotFoundError, match="Participant not found"):
        profile_service.set_self(db, user, rich, participant_id(db, bobs, "Alex"), True)
    with pytest.raises(NotFoundError, match="Conversation not found"):
        profile_service.set_self(db, user, bobs, participant_id(db, bobs, "Alex"), True)


def test_a_you_are_saved_elsewhere_without_the_lock_is_a_409_and_the_session_still_works(db, user, rich, monkeypatch):
    profile_service.list_participants(db, user, db.get(Conversation, rich))
    alex, sam = participant_id(db, rich, "Alex"), participant_id(db, rich, "Sam")
    real_set_self = profile_repository.set_self

    def another_choice_is_committed_first(db_, conversation_id, chosen, is_self):
        # What a request that skipped the lock could commit between this change's two statements;
        # uq_participants_one_self then stops this one.
        db_.execute(update(Participant).where(Participant.id == sam).values(is_self=True))
        db_.commit()
        raise IntegrityError("UPDATE participants", {}, Exception("uq_participants_one_self"))

    monkeypatch.setattr(profile_repository, "set_self", another_choice_is_committed_first)
    with pytest.raises(ConflictError, match="changed at the same time"):
        profile_service.set_self(db, user, rich, alex, True)
    monkeypatch.setattr(profile_repository, "set_self", real_set_self)

    assert [p.is_self for p in profile_service.set_self(db, user, rich, alex, True)] == [True, False]


# ---------- notes ----------

def test_a_note_is_added_about_a_participant_or_the_relationship(db, user, rich):
    profile_service.list_participants(db, user, db.get(Conversation, rich))
    sam = participant_id(db, rich, "Sam")

    about_sam = note(db, user, rich, sam)
    about_us = note(db, user, rich, None, "We met at university", category="relationship_context", setting="in_person")

    assert (about_sam.participant_id, about_sam.status, about_sam.has_history) == (sam, "active", False)
    assert [n.statement for n in profile_service.get_profile(db, user, rich, sam).notes] == ["Dislikes texting"]
    assert [n.id for n in profile_service.get_profile(db, user, rich).notes] == [about_us.id]


def test_editing_keeps_the_old_version_and_links_it_to_the_new_one(db, user, rich):
    first = note(db, user, rich)

    edited = profile_service.edit_note(db, user, rich, first.id, {"statement": "Prefers calls", "setting": "general"})

    assert (edited.statement, edited.setting, edited.category, edited.has_history) == (
        "Prefers calls", "general", "communication_preference", True,
    )
    old = db.get(ProfileFact, first.id)
    db.refresh(old)
    assert (old.status, old.superseded_by_id, old.statement, old.setting) == ("superseded", edited.id, "Dislikes texting", "online")
    assert [v.id for v in profile_service.fact_history(db, user, rich, first.id)] == [edited.id, first.id]
    assert [v.id for v in profile_service.fact_history(db, user, rich, edited.id)] == [edited.id, first.id]
    shown = profile_service.get_profile(db, user, rich).notes
    assert [(n.id, n.has_history) for n in shown] == [(edited.id, True)]


def test_an_edit_that_changes_nothing_writes_nothing(db, user, rich):
    first = note(db, user, rich)

    same = profile_service.edit_note(db, user, rich, first.id, {"statement": "Dislikes texting", "setting": "online"})

    assert same.id == first.id
    assert count_facts(db) == 1


def test_editing_or_deleting_an_older_version_is_a_409_and_changes_nothing(db, user, rich):
    first = note(db, user, rich)
    current = profile_service.edit_note(db, user, rich, first.id, {"statement": "Prefers calls"})

    with pytest.raises(ConflictError, match="changed or deleted"):
        profile_service.edit_note(db, user, rich, first.id, {"statement": "Something else"})
    with pytest.raises(ConflictError, match="changed or deleted"):
        profile_service.delete_note(db, user, rich, first.id)

    assert sorted(db.scalars(select(ProfileFact.id))) == [first.id, current.id]
    assert db.get(ProfileFact, current.id).statement == "Prefers calls"


def test_a_missing_note_or_one_from_another_conversation_is_a_409_but_another_users_conversation_is_a_404(db, user, rich):
    other = add_chat(db, user, days(0, 2), content_hash="b" * 64)
    elsewhere = note(db, user, other)
    bob = add_user(db, "bob@example.com")
    bobs = add_chat(db, bob, days(0, 2))

    for fact_id in (elsewhere.id, 999):
        with pytest.raises(ConflictError):
            profile_service.edit_note(db, user, rich, fact_id, {"statement": "x"})
        with pytest.raises(ConflictError):
            profile_service.delete_note(db, user, rich, fact_id)
    with pytest.raises(NotFoundError):
        profile_service.edit_note(db, bob, other, elsewhere.id, {"statement": "x"})
    with pytest.raises(NotFoundError):
        note(db, user, bobs)
    with pytest.raises(NotFoundError, match="Note not found"):
        profile_service.fact_history(db, user, rich, elsewhere.id)
    assert db.get(ProfileFact, elsewhere.id).statement == "Dislikes texting"


def test_deleting_the_current_version_removes_the_whole_history(db, user, rich):
    first = note(db, user, rich)
    second = profile_service.edit_note(db, user, rich, first.id, {"statement": "Prefers calls"})
    third = profile_service.edit_note(db, user, rich, second.id, {"category": "background"})
    kept = note(db, user, rich, None, "Has two cats")

    profile_service.delete_note(db, user, rich, third.id)

    assert list(db.scalars(select(ProfileFact.id))) == [kept.id]


def test_measured_facts_cannot_be_edited_or_deleted(db, user, rich):
    profile_service.refresh_measured(db, user, rich)
    share = measured(db, rich, "Alex", "message_share")

    with pytest.raises(InvalidInputError, match="can't be edited or deleted"):
        profile_service.edit_note(db, user, rich, share.id, {"statement": "Talks a lot"})
    with pytest.raises(InvalidInputError, match="can't be edited or deleted"):
        profile_service.delete_note(db, user, rich, share.id)
    assert measured(db, rich, "Alex", "message_share").statement == "Sent 67% of the messages."


def test_a_conditional_update_that_misses_rolls_back_the_new_version(db, user, rich, monkeypatch):
    first = note(db, user, rich)
    monkeypatch.setattr(profile_repository, "supersede", lambda *args, **kwargs: 0)  # as if changed meanwhile

    with pytest.raises(ConflictError, match="changed or deleted"):
        profile_service.edit_note(db, user, rich, first.id, {"statement": "Prefers calls"})

    assert list(db.scalars(select(ProfileFact.statement))) == ["Dislikes texting"]


def test_a_relationship_note_stays_about_the_relationship_when_edited(db, user, rich):
    first = note(db, user, rich, None, "We met at university", category="relationship_context")

    edited = profile_service.edit_note(db, user, rich, first.id, {"statement": "We met in Porto"})

    assert edited.participant_id is None
    assert [n.id for n in profile_service.get_profile(db, user, rich).notes] == [edited.id]


def test_a_successor_keeps_the_identity_of_its_history(db, user, rich):
    profile_service.refresh_measured(db, user, rich)
    other = add_chat(db, user, days(0, 2), content_hash="b" * 64)
    a_note = db.get(ProfileFact, note(db, user, rich).id)
    share = measured(db, rich, "Alex", "message_share")
    refusals = [
        (a_note, {"participant_id": participant_id(db, rich, "Sam")}),
        (a_note, {"source": "chat_observed"}),
        (a_note, {"conversation_id": other}),
        (share, {"metric": "reply_time"}),
        (share, {"participant_id": participant_id(db, rich, "Sam")}),
        (a_note, {"status": "retired"}),  # not a field a successor sets
    ]

    for predecessor, changes in refusals:
        with pytest.raises(ValueError):
            profile_repository.add_successor(db, predecessor, **changes)
    db.rollback()
    assert count_facts(db, ProfileFact.source == "user_provided") == 1


# ---------- measured facts ----------

def test_the_first_refresh_measures_everyone_and_records_what_it_covered(db, user, rich):
    assert profile_service.get_profile(db, user, rich).measurement.out_of_date

    status = profile_service.refresh_measured(db, user, rich)

    assert (status.out_of_date, status.measured_message_count, status.message_count, status.method) == (False, 36, 36, 1)
    alex = profile_service.get_profile(db, user, rich, participant_id(db, rich, "Alex"))
    assert [f.metric for f in alex.measured] == list(chat_facts.METRICS)
    assert [f.statement for f in alex.measured] == [
        "Sent 67% of the messages.", "Typical message length: 8 characters (median).",
        "Started 100% of interaction sessions.", "Median reply time: 3 minutes.",
    ]
    share = alex.measured[0]
    assert (share.method, share.value, share.sample, share.basis_message_count) == (
        1, 67, {"participant_messages": 24, "total_messages": 36}, 36,
    )
    assert (share.source, share.category, share.setting) == ("chat_observed", "interaction_pattern", "online")
    assert db.execute(select(Participant.measured_message_count, Participant.measured_method_version)).all() == [(36, 1)] * 2


def test_a_participant_with_no_qualifying_metric_is_still_marked_as_measured(db, user):
    small = add_chat(db, user, day(0))

    status = profile_service.refresh_measured(db, user, small)

    assert not status.out_of_date
    assert count_facts(db) == 0
    assert db.execute(select(Participant.measured_message_count, Participant.measured_method_version)).all() == [(3, 1)] * 2


def test_an_append_that_leaves_a_value_unchanged_adds_no_version_but_confirms_it(db, user, rich):
    profile_service.refresh_measured(db, user, rich)
    before = measured(db, rich, "Sam", "typical_length")
    confirmed_at = before.updated_at
    append(db, rich, day(12))  # same lengths and timing: every value stays

    assert profile_service.get_profile(db, user, rich).measurement.out_of_date
    profile_service.refresh_measured(db, user, rich)

    after = measured(db, rich, "Sam", "typical_length")
    db.refresh(after)
    assert after.id == before.id
    assert (after.basis_message_count, after.data["sample"]) == (39, {"messages": 13, "median_characters": 20})
    assert after.updated_at >= confirmed_at
    assert count_facts(db, ProfileFact.status != "active") == 0  # no version anywhere


def test_a_changed_value_adds_a_version_and_keeps_the_old_one(db, user, rich):
    profile_service.refresh_measured(db, user, rich)
    old = measured(db, rich, "Sam", "message_share")
    append(db, rich, days(12, 24, extra=()) + [
        Message(START + timedelta(days=30, minutes=i), "Sam", "more") for i in range(12)
    ])

    profile_service.refresh_measured(db, user, rich)

    new = measured(db, rich, "Sam", "message_share")
    db.refresh(old)
    assert (old.status, old.superseded_by_id, old.data["value"], old.basis_message_count) == ("superseded", new.id, 33, 36)
    assert (new.data["value"], new.basis_message_count) == (43, 84)  # 36 of 84 messages: 42.86%
    history = profile_service.fact_history(db, user, rich, new.id)
    assert [(v.value, v.status) for v in history] == [(43, "active"), (33, "superseded")]


def test_a_new_sender_gets_measured_facts(db, user, rich):
    profile_service.refresh_measured(db, user, rich)
    kim = [Message(START + timedelta(days=40 + n, minutes=1), "Kim", "k" * 4) for n in range(10)]
    append(db, rich, [m for pair in zip(days(40, 50)[::3], kim) for m in pair])

    profile_service.refresh_measured(db, user, rich)

    assert measured(db, rich, "Kim", "typical_length").data["value"] == 4


def test_a_second_refresh_writes_nothing(db, user, rich, monkeypatch):
    profile_service.refresh_measured(db, user, rich)
    rows = db.execute(select(ProfileFact.id, ProfileFact.updated_at, ProfileFact.data)).all()
    writes = []
    monkeypatch.setattr(profile_repository, "mark_measured", lambda *args: writes.append(args))

    status = profile_service.refresh_measured(db, user, rich)

    assert not status.out_of_date
    assert writes == []
    assert db.execute(select(ProfileFact.id, ProfileFact.updated_at, ProfileFact.data)).all() == rows


def test_a_failed_refresh_leaves_the_facts_as_they_were_and_still_out_of_date(db, user, rich, monkeypatch):
    profile_service.refresh_measured(db, user, rich)
    rows = db.execute(select(ProfileFact.id, ProfileFact.status, ProfileFact.data)).all()
    append(db, rich, days(12, 24) + [Message(START + timedelta(days=30), "Sam", "more")] * 12)

    def fail(*args):
        raise RuntimeError("database went away")

    monkeypatch.setattr(profile_repository, "mark_measured", fail)
    with pytest.raises(RuntimeError):
        profile_service.refresh_measured(db, user, rich)
    db.rollback()  # what closing the request's session does

    assert db.execute(select(ProfileFact.id, ProfileFact.status, ProfileFact.data)).all() == rows
    assert profile_service.get_profile(db, user, rich).measurement.out_of_date


def test_refreshing_a_deleted_or_another_users_conversation_is_a_404(db, user, rich):
    bob = add_user(db, "bob@example.com")

    with pytest.raises(NotFoundError):
        profile_service.refresh_measured(db, bob, rich)
    conversation_service.delete_conversation(db, user, rich)
    with pytest.raises(NotFoundError):
        profile_service.refresh_measured(db, user, rich)


def test_a_refresh_that_loses_to_one_that_skipped_the_lock_keeps_nothing_of_its_own(db, user, rich, monkeypatch):
    real_add_fact = profile_repository.add_fact

    def a_parallel_refresh_wrote_first(db_, **fields):
        if fields["metric"] == "reply_time" and not hasattr(a_parallel_refresh_wrote_first, "done"):
            a_parallel_refresh_wrote_first.done = True
            real_add_fact(db_, **fields)  # the same current value, written "elsewhere" first
        return real_add_fact(db_, **fields)

    monkeypatch.setattr(profile_repository, "add_fact", a_parallel_refresh_wrote_first)
    status = profile_service.refresh_measured(db, user, rich)

    assert status.out_of_date  # nothing of this refresh was kept
    assert count_facts(db) == 0


# ---------- method versions ----------

def test_a_new_method_makes_everyone_out_of_date_even_without_facts(db, user, monkeypatch):
    small = add_chat(db, user, day(0))
    profile_service.refresh_measured(db, user, small)
    monkeypatch.setattr(chat_facts, "METHOD_VERSION", 2)

    assert profile_service.get_profile(db, user, small).measurement.out_of_date
    profile_service.refresh_measured(db, user, small)

    assert count_facts(db) == 0  # the new method's thresholds are still not met
    assert db.execute(select(Participant.measured_method_version)).scalars().all() == [2, 2]
    assert not profile_service.get_profile(db, user, small).measurement.out_of_date


def test_a_new_method_that_lowers_a_threshold_creates_the_first_facts(db, user, monkeypatch):
    small = add_chat(db, user, day(0))
    profile_service.refresh_measured(db, user, small)
    monkeypatch.setattr(chat_facts, "METHOD_VERSION", 2)
    monkeypatch.setattr(chat_facts, "SHARE_MIN_MESSAGES", 3)

    profile_service.refresh_measured(db, user, small)

    share = measured(db, small, "Alex", "message_share")
    assert (share.data["method"], share.data["value"]) == (2, 67)


def test_a_new_method_versions_unchanged_values_and_retires_what_no_longer_qualifies(db, user, rich, monkeypatch):
    profile_service.refresh_measured(db, user, rich)
    old_share, old_reply = measured(db, rich, "Sam", "message_share"), measured(db, rich, "Sam", "reply_time")
    monkeypatch.setattr(chat_facts, "METHOD_VERSION", 2)
    monkeypatch.setattr(chat_facts, "REPLIES_MIN", 100)

    profile_service.refresh_measured(db, user, rich)

    new_share = measured(db, rich, "Sam", "message_share")
    db.refresh(old_share)
    db.refresh(old_reply)
    assert (new_share.data["method"], new_share.data["value"]) == (2, 33)  # same value, new method: a new version
    assert (old_share.status, old_share.superseded_by_id) == ("superseded", new_share.id)
    assert (old_reply.status, old_reply.superseded_by_id) == ("retired", None)  # no successor
    assert measured(db, rich, "Sam", "reply_time") is None
    assert "reply_time" not in [f.metric for f in profile_service.get_profile(db, user, rich, old_reply.participant_id).measured]

    # Qualifying again starts a new line; the history shows both lines.
    monkeypatch.setattr(chat_facts, "METHOD_VERSION", 3)
    monkeypatch.setattr(chat_facts, "REPLIES_MIN", 10)
    profile_service.refresh_measured(db, user, rich)

    again = measured(db, rich, "Sam", "reply_time")
    history = profile_service.fact_history(db, user, rich, again.id)
    assert [(v.id, v.status, v.method) for v in history] == [(again.id, "active", 3), (old_reply.id, "retired", 1)]


# ---------- every history is a straight chain with one identity ----------

def test_after_a_mixed_run_every_history_is_a_straight_chain_with_one_identity(db, user, rich, monkeypatch):
    first = note(db, user, rich)
    profile_service.refresh_measured(db, user, rich)
    second = profile_service.edit_note(db, user, rich, first.id, {"statement": "Prefers calls"})
    append(db, rich, days(12, 20) + [Message(START + timedelta(days=30), "Sam", "more")] * 15)
    profile_service.refresh_measured(db, user, rich)
    profile_service.edit_note(db, user, rich, second.id, {"category": "background"})
    note(db, user, rich, None, "We met at university", category="relationship_context")
    monkeypatch.setattr(chat_facts, "METHOD_VERSION", 2)
    monkeypatch.setattr(chat_facts, "REPLIES_MIN", 100)
    profile_service.refresh_measured(db, user, rich)

    facts = {fact.id: fact for fact in db.scalars(select(ProfileFact))}
    predecessor = {fact.superseded_by_id: fact for fact in facts.values() if fact.superseded_by_id is not None}
    heads = [fact for fact in facts.values() if fact.superseded_by_id is None]
    seen = []
    for head in heads:
        chain = [head]
        while chain[-1].id in predecessor:
            chain.append(predecessor[chain[-1].id])
        seen += [fact.id for fact in chain]
        identity = {(f.conversation_id, f.participant_id, f.source, f.metric) for f in chain}
        assert len(identity) == 1, chain
        assert head.status in ("active", "retired") and all(f.status == "superseded" for f in chain[1:])
        assert [f.id for f in chain] == sorted((f.id for f in chain), reverse=True)
    assert sorted(seen) == sorted(facts)  # every version is on exactly one chain
