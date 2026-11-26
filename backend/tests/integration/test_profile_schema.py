"""The database's own rules for participants and profile_facts, on SQLite (default run) and on the
migrated PostgreSQL test database (`pytest -m postgres`). Every test runs on both.

Each rule is checked by a write that breaks it, after the valid setup was committed."""

from datetime import datetime

import pytest
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.infrastructure.models import Conversation, Participant, ProfileFact, User

NINE = datetime(2026, 10, 10, 9, 0)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def db(request):
    if request.param == "sqlite":
        factory = request.getfixturevalue("db_session_factory")
    else:
        factory = sessionmaker(bind=request.getfixturevalue("migrated_postgres"), autoflush=False)
    with factory() as session:
        yield session


def add_conversation(db, email="alice@example.com", content_hash="a" * 64) -> int:
    user_id = db.scalar(select(User.id).where(User.email == email))
    if user_id is None:
        user_id = db.scalar(insert(User).values(email=email, username="u", password_hash="$argon2id$x").returning(User.id))
    return db.scalar(insert(Conversation).values(
        user_id=user_id, title="Chat", original_filename="chat.txt", content_hash=content_hash, message_count=0,
        first_message_at=NINE, last_message_at=NINE, date_order="day_first", date_order_ambiguous=False,
    ).returning(Conversation.id))


def add_participant(db, conversation_id, sender="Alex", **fields) -> int:
    return db.scalar(insert(Participant).values(conversation_id=conversation_id, sender=sender, **fields)
                     .returning(Participant.id))


def add_note(db, conversation_id, participant_id=None, **fields) -> int:
    """One of the user's own facts (user_provided)."""
    values = {"source": "user_provided", "category": "background", "setting": "general",
              "statement": "Lives in Lisbon", "status": "active"} | fields
    return db.scalar(insert(ProfileFact).values(conversation_id=conversation_id, participant_id=participant_id, **values)
                     .returning(ProfileFact.id))


def add_measured(db, conversation_id, participant_id, metric="message_share", **fields) -> int:
    values = {"source": "chat_observed", "category": "interaction_pattern", "setting": "online",
              "statement": "Sent 50% of the messages.", "status": "active", "metric": metric,
              "data": {"method": 1, "value": 50, "sample": {"participant_messages": 5, "total_messages": 10}},
              "basis_message_count": 10} | fields
    return db.scalar(insert(ProfileFact).values(conversation_id=conversation_id, participant_id=participant_id, **values)
                     .returning(ProfileFact.id))


def supersede(db, older_id, newer_id) -> None:
    db.execute(update(ProfileFact).where(ProfileFact.id == older_id)
               .values(status="superseded", superseded_by_id=newer_id))


def rejected(db, write, *names):
    """The committed setup stays; `write` must fail with an integrity error naming one of `names`
    (PostgreSQL names the constraint; SQLite names a CHECK, or the columns of a UNIQUE)."""
    db.commit()
    with pytest.raises(IntegrityError) as error:
        write()
        db.flush()
    db.rollback()
    message = str(error.value.orig)
    assert any(name in message for name in names), message


def ids(db, *conditions) -> list[int]:
    return list(db.scalars(select(ProfileFact.id).where(*conditions).order_by(ProfileFact.id)))


FOREIGN_KEY = "FOREIGN KEY constraint failed"  # SQLite does not say which one


# ---------- participants ----------

def test_one_participant_per_sender_and_at_most_one_you_are_per_conversation(db):
    first, second = add_conversation(db), add_conversation(db, content_hash="b" * 64)
    add_participant(db, first, "Alex", is_self=True)
    add_participant(db, first, "Sam")
    add_participant(db, second, "Alex", is_self=True)  # another conversation may have its own

    rejected(db, lambda: add_participant(db, first, "Kim", is_self=True), "uq_participants_one_self", "participants.conversation_id")
    rejected(db, lambda: add_participant(db, first, "Alex"), "uq_participants_conversation_id_sender", "participants.sender")
    rejected(db, lambda: add_participant(db, first, ""), "ck_participants_sender_not_empty")


def test_the_measured_markers_are_set_together_and_never_below_their_minimum(db):
    conversation = add_conversation(db)
    add_participant(db, conversation, "Alex", measured_message_count=0, measured_method_version=1)

    rejected(db, lambda: add_participant(db, conversation, "Sam", measured_message_count=10), "ck_participants_measured_together")
    rejected(db, lambda: add_participant(db, conversation, "Sam", measured_method_version=1), "ck_participants_measured_together")
    rejected(db, lambda: add_participant(db, conversation, "Sam", measured_message_count=-1, measured_method_version=1),
             "ck_participants_measured_count")
    rejected(db, lambda: add_participant(db, conversation, "Sam", measured_message_count=1, measured_method_version=0),
             "ck_participants_method_version")


# ---------- which conversation and participant a fact belongs to ----------

def test_a_facts_participant_must_belong_to_the_facts_conversation(db):
    mine = add_conversation(db)
    other_of_mine = add_conversation(db, content_hash="b" * 64)
    someone_elses = add_conversation(db, email="bob@example.com")
    alex = add_participant(db, mine, "Alex")
    alex_elsewhere = add_participant(db, other_of_mine, "Alex")
    bobs_contact = add_participant(db, someone_elses, "Alex")

    assert add_note(db, mine, alex)
    assert add_note(db, mine, None)  # a relationship fact: no participant
    rejected(db, lambda: add_note(db, mine, alex_elsewhere), "fk_profile_facts_participant", FOREIGN_KEY)
    rejected(db, lambda: add_note(db, mine, bobs_contact), "fk_profile_facts_participant", FOREIGN_KEY)
    rejected(db, lambda: add_measured(db, mine, bobs_contact), "fk_profile_facts_participant", FOREIGN_KEY)


def test_deleting_cascades_from_users_and_conversations_to_participants_and_facts(db):
    kept, deleted = add_conversation(db), add_conversation(db, content_hash="b" * 64)
    for conversation in (kept, deleted):
        alex = add_participant(db, conversation, "Alex")
        add_note(db, conversation, alex)
        add_note(db, conversation, None)
        add_measured(db, conversation, alex)
    db.commit()

    db.execute(delete(Conversation).where(Conversation.id == deleted))
    assert set(db.scalars(select(Participant.conversation_id))) == {kept}
    assert set(db.scalars(select(ProfileFact.conversation_id))) == {kept}

    db.execute(delete(Participant))  # a participant's facts go with it; relationship facts stay
    assert db.scalars(select(ProfileFact.participant_id)).all() == [None]

    db.execute(delete(User))
    assert db.scalar(select(func.count()).select_from(ProfileFact)) == 0


# ---------- the two shapes of a fact ----------

def test_a_measured_fact_needs_a_participant_a_metric_data_and_a_basis(db):
    conversation = add_conversation(db)
    alex = add_participant(db, conversation)

    for missing in ("metric", "data", "basis_message_count"):
        rejected(db, lambda: add_measured(db, conversation, alex, **{missing: None}), "ck_profile_facts_shape")
    rejected(db, lambda: add_measured(db, conversation, None), "ck_profile_facts_shape")


def test_a_users_own_fact_has_no_metric_data_or_basis(db):
    conversation = add_conversation(db)
    alex = add_participant(db, conversation)

    rejected(db, lambda: add_note(db, conversation, alex, metric="message_share"), "ck_profile_facts_shape")
    rejected(db, lambda: add_note(db, conversation, alex, data={"value": 1}), "ck_profile_facts_shape")
    rejected(db, lambda: add_note(db, conversation, alex, basis_message_count=3), "ck_profile_facts_shape")
    rejected(db, lambda: add_note(db, conversation, alex, source="llm_inferred"), "ck_profile_facts_shape")


def test_none_is_stored_as_sql_null_not_as_json_null(db):
    conversation = add_conversation(db)
    add_note(db, conversation, None, data=None)  # Core insert
    db.add(ProfileFact(conversation_id=conversation, source="user_provided", category="background",
                       setting="general", statement="Has two cats", status="active", data=None))  # ORM
    db.commit()

    assert db.scalar(text("SELECT count(*) FROM profile_facts WHERE data IS NULL")) == 2


@pytest.mark.parametrize("field, value, constraint", [
    ("category", "interpretation", "ck_profile_facts_category"),
    ("setting", "phone", "ck_profile_facts_setting"),
    ("status", "proposed", "ck_profile_facts_status"),
    ("status", "retired", "ck_profile_facts_retired_is_measured"),  # only measured facts can be retired
    ("statement", "", "ck_profile_facts_statement_length"),
    ("statement", "x" * 501, "ck_profile_facts_statement_length"),
])
def test_values_outside_the_allowed_sets_and_lengths_are_rejected(db, field, value, constraint):
    conversation = add_conversation(db)

    rejected(db, lambda: add_note(db, conversation, None, **{field: value}), constraint)


def test_statement_length_counts_characters_up_to_500(db):
    conversation = add_conversation(db)

    assert add_note(db, conversation, None, statement=chr(0x1F600) * 500)  # 500 characters, 1,000 UTF-16 units
    rejected(db, lambda: add_measured(db, conversation, add_participant(db, conversation), metric="speed"),
             "ck_profile_facts_metric")
    rejected(db, lambda: add_measured(db, conversation, add_participant(db, conversation, "Sam"), basis_message_count=-1),
             "ck_profile_facts_basis")


def test_retired_measured_facts_are_allowed(db):
    conversation = add_conversation(db)

    assert add_measured(db, conversation, add_participant(db, conversation), status="retired")


# ---------- version chains ----------

def test_a_version_may_point_to_a_newer_one_and_is_then_superseded(db):
    conversation = add_conversation(db)
    old, new = add_note(db, conversation), add_note(db, conversation, statement="Lives in Porto")

    supersede(db, old, new)
    db.commit()

    assert db.execute(select(ProfileFact.status, ProfileFact.superseded_by_id).where(ProfileFact.id == old)).one() == ("superseded", new)


def test_links_to_an_older_version_or_to_itself_are_rejected(db):
    conversation = add_conversation(db)
    old, new = add_note(db, conversation), add_note(db, conversation)

    rejected(db, lambda: supersede(db, new, old), "ck_profile_facts_successor_is_newer")
    rejected(db, lambda: supersede(db, old, old), "ck_profile_facts_successor_is_newer")


def test_a_two_step_cycle_is_rejected_at_its_second_link(db):
    conversation = add_conversation(db)
    first, second = add_note(db, conversation), add_note(db, conversation)
    supersede(db, first, second)

    rejected(db, lambda: supersede(db, second, first), "ck_profile_facts_successor_is_newer")


def test_two_versions_cannot_share_a_successor(db):
    conversation = add_conversation(db)
    first, second, third = add_note(db, conversation), add_note(db, conversation), add_note(db, conversation)
    supersede(db, first, third)

    rejected(db, lambda: supersede(db, second, third), "uq_profile_facts_superseded_by_id", "profile_facts.superseded_by_id")


def test_a_successor_must_be_in_the_same_conversation(db):
    mine, other_of_mine = add_conversation(db), add_conversation(db, content_hash="b" * 64)
    someone_elses = add_conversation(db, email="bob@example.com")
    old = add_note(db, mine)
    newer_elsewhere, newer_of_someone_else = add_note(db, other_of_mine), add_note(db, someone_elses)

    rejected(db, lambda: supersede(db, old, newer_elsewhere), "fk_profile_facts_successor", FOREIGN_KEY)
    rejected(db, lambda: supersede(db, old, newer_of_someone_else), "fk_profile_facts_successor", FOREIGN_KEY)


def test_superseded_means_exactly_having_a_successor(db):
    conversation = add_conversation(db)
    old, new = add_note(db, conversation), add_note(db, conversation)

    rejected(db, lambda: db.execute(update(ProfileFact).where(ProfileFact.id == old).values(status="superseded")),
             "ck_profile_facts_superseded_has_successor")
    rejected(db, lambda: db.execute(update(ProfileFact).where(ProfileFact.id == old).values(superseded_by_id=new)),
             "ck_profile_facts_superseded_has_successor")


def test_deleting_the_current_version_deletes_its_whole_history(db):
    conversation = add_conversation(db)
    first, second, third = add_note(db, conversation), add_note(db, conversation), add_note(db, conversation)
    unrelated = add_note(db, conversation, statement="Has two cats")
    supersede(db, first, second)
    supersede(db, second, third)
    db.commit()

    db.execute(delete(ProfileFact).where(ProfileFact.id == third))
    db.commit()

    assert ids(db) == [unrelated]


def test_ids_freed_by_a_delete_still_give_a_valid_chain(db):
    # SQLite gives a new row the largest id plus one, so ids come back after a delete.
    conversation = add_conversation(db)
    old, new = add_note(db, conversation), add_note(db, conversation)
    supersede(db, old, new)
    db.execute(delete(ProfileFact).where(ProfileFact.id == new))
    db.commit()

    again, edited = add_note(db, conversation), add_note(db, conversation)
    supersede(db, again, edited)
    db.commit()

    assert again < edited
    assert ids(db, ProfileFact.status == "active") == [edited]


# ---------- one current measured value ----------

def test_one_current_measured_value_per_participant_and_metric(db):
    conversation = add_conversation(db)
    alex, sam = add_participant(db, conversation, "Alex"), add_participant(db, conversation, "Sam")
    first = add_measured(db, conversation, alex)
    add_measured(db, conversation, alex, metric="typical_length")  # another metric
    add_measured(db, conversation, sam)  # another participant

    rejected(db, lambda: add_measured(db, conversation, alex), "uq_profile_facts_current_measure",
             "profile_facts.participant_id, profile_facts.metric")

    # History does not count: a superseded and a retired value next to a new current one.
    second = add_measured(db, conversation, alex, status="retired")
    db.execute(update(ProfileFact).where(ProfileFact.id == first).values(status="retired"))
    third = add_measured(db, conversation, alex)
    db.execute(update(ProfileFact).where(ProfileFact.id == first).values(status="superseded", superseded_by_id=third))
    db.commit()
    assert ids(db, ProfileFact.participant_id == alex, ProfileFact.metric == "message_share") == [first, second, third]


def test_a_participant_may_have_any_number_of_the_users_own_facts(db):
    conversation = add_conversation(db)
    alex = add_participant(db, conversation)

    assert len({add_note(db, conversation, alex) for _ in range(3)}) == 3
