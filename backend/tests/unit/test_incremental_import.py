"""Incremental imports through the service, on SQLite: continuing a stored conversation, asking
when unsure, explicit confirmations checked against a fresh decision, and the import history.
Row locks need PostgreSQL: see tests/integration/test_import_concurrency.py."""

from datetime import datetime

import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ConflictError, InvalidInputError, NotFoundError, PayloadTooLargeError
from app.domain import continuity
from app.domain.entities import Message, ParsedChat
from app.domain.imports import fingerprint
from app.infrastructure import conversation_repository, import_repository
from app.infrastructure.models import Conversation, User
from app.services import conversation_service

FILENAME = "WhatsApp Chat with Alex.txt"


def line(minute, sender, text=None, date="10/10/2026"):
    hour, minute_of_hour = divmod(minute, 60)
    return f"{date}, {hour:02d}:{minute_of_hour:02d} - {sender}: {text or f'message {minute}'}\n"


def chat(start, stop, *extra, date="10/10/2026"):
    """Alex and Sam taking turns, one message a minute from `start` to `stop - 1`, then `extra` lines."""
    return "".join(line(i, ("Alex", "Sam")[i % 2], date=date) for i in range(start, stop)) + "".join(extra)


# A chat whose last stored message is "ok"; the newer export has a second "ok" in the same minute.
WITH_OK = chat(0, 29, line(29, "Sam", "ok"))
NEWER_WITH_OK = chat(0, 29, line(29, "Sam", "ok"), line(29, "Sam", "ok"), line(30, "Alex"))


def add_user(db, email="alice@example.com") -> int:
    user = User(email=email, username=email.split("@")[0], password_hash="$argon2id$x")
    db.add(user)
    db.commit()
    return user.id


def run(db, user_id, text, filename=FILENAME, **fields):
    return conversation_service.import_whatsapp_export(
        db, user_id=user_id, filename=filename, data=text.encode(), **fields
    )


def confirm(db, user_id, text, answer, action, **fields):
    """The explicit request the frontend sends for one of `answer`'s choices."""
    choice = next(c for c in answer.choices if c.action == action)
    if action != "create_new":
        fields |= {"conversation_id": choice.conversation.id, "expected_new_count": len(choice.messages)}
    return run(db, user_id, text, action=action, expected_file_hash=answer.file_hash, expected_reason=answer.reason, **fields)


def history(db, user_id):
    """(status, reason, conversation, parsed, added, skipped, changed, first position), oldest first."""
    rows = import_repository.list_batches(db, user_id, offset=0, limit=500)
    return [
        (b.status, b.reason, b.conversation_id, b.parsed_count, b.added_count, b.skipped_count, b.changed_count, b.first_position)
        for b, _ in reversed(rows)
    ]


def stored(db, user_id, conversation_id):
    return [(m.position, m.content) for m in conversation_repository.get_messages(db, user_id, conversation_id, limit=500)]


@pytest.fixture
def user(db):
    return add_user(db)


# ---------- automatic outcomes ----------

def test_a_new_chat_is_created_and_recorded(db, user):
    result = run(db, user, chat(0, 30))

    assert (result.status, result.reason, result.conversation.message_count) == ("created", None, 30)
    assert result.file_hash == fingerprint(chat(0, 30))
    assert history(db, user) == [("created", None, result.conversation.id, 30, 30, None, None, 0)]


def test_a_newer_export_appends_only_its_new_messages_to_the_same_conversation(db, user):
    first = run(db, user, chat(0, 30)).conversation.id

    result = run(db, user, chat(0, 33))

    assert (result.status, result.conversation.id, result.conversation.message_count) == ("appended", first, 33)
    assert stored(db, user, first) == [(i, f"message {i}") for i in range(33)]
    assert result.counts == continuity.Counts(parsed=33, already_imported=30, changed_in_history=0, safe=3, skipped=0)
    assert history(db, user)[-1] == ("appended", None, first, 33, 3, 0, 0, 30)


def test_positions_stay_contiguous_over_several_appends(db, user):
    first = run(db, user, chat(0, 30)).conversation.id
    run(db, user, chat(0, 35))
    run(db, user, chat(0, 41))

    assert [position for position, _ in stored(db, user, first)] == list(range(41))
    assert conversation_repository.get_conversation(db, user, first).message_count == 41
    assert [row[4] for row in history(db, user)] == [30, 5, 6]


def test_first_and_last_stay_the_earliest_and_latest_times_after_an_append(db, user):
    first = run(db, user, chat(100, 130)).conversation.id

    result = run(db, user, chat(100, 130, line(50, "Alex", "after the clocks went back"), line(131, "Sam")))

    assert (result.status, result.conversation.id) == ("appended", first)
    assert (result.conversation.first_message_at, result.conversation.last_message_at) == (
        datetime(2026, 10, 10, 0, 50), datetime(2026, 10, 10, 2, 11),
    )


def test_an_export_with_nothing_new_is_unchanged_and_writes_no_messages(db, user):
    first = run(db, user, chat(0, 30)).conversation.id

    result = run(db, user, "exported again\n" + chat(0, 30))  # another file, the same messages

    assert (result.status, result.reason, result.conversation.id) == ("unchanged", "no_new_messages", first)
    assert len(stored(db, user, first)) == 30
    assert history(db, user)[-1] == ("unchanged", "no_new_messages", first, 30, 0, 0, 0, None)


def test_an_older_export_is_unchanged(db, user):
    first = run(db, user, chat(0, 40)).conversation.id

    result = run(db, user, chat(0, 25))

    assert (result.status, result.reason, result.conversation.id) == ("unchanged", "older_export", first)
    assert len(stored(db, user, first)) == 40


# ---------- the same file again ----------

def test_a_file_that_created_appended_or_changed_nothing_counts_as_already_imported(db, user):
    first = run(db, user, chat(0, 30)).conversation.id
    run(db, user, chat(0, 33))
    run(db, user, "exported again\n" + chat(0, 33))

    for text in (chat(0, 30), chat(0, 33), "exported again\n" + chat(0, 33)):
        with pytest.raises(ConflictError, match="already been imported"):
            run(db, user, text.replace("\n", "\r\n"))  # the same file, other line endings

    assert [row[:3] for row in history(db, user)[-3:]] == [("rejected", "already_imported", first)] * 3
    assert len(stored(db, user, first)) == 33


def test_a_question_a_refused_choice_or_a_failure_never_blocks_the_same_file(db, user, monkeypatch):
    run(db, user, WITH_OK)
    assert run(db, user, NEWER_WITH_OK).status == "needs_confirmation"
    assert run(db, user, NEWER_WITH_OK).status == "needs_confirmation"  # asked again, not "already imported"

    with pytest.raises(ConflictError):
        run(db, user, NEWER_WITH_OK, action="append", expected_file_hash=fingerprint(NEWER_WITH_OK),
            expected_reason="identical_looking", conversation_id=1, expected_new_count=99)
    assert run(db, user, NEWER_WITH_OK).status == "needs_confirmation"

    monkeypatch.setattr(conversation_repository, "add_conversation", failing)
    with pytest.raises(RuntimeError):
        run(db, user, chat(500, 510), filename="other.txt")
    monkeypatch.undo()
    assert run(db, user, chat(500, 510), filename="other.txt").status == "created"
    assert [row[0] for row in history(db, user)] == [
        "created", "needs_confirmation", "needs_confirmation", "rejected", "needs_confirmation", "failed", "created",
    ]


def test_after_deleting_the_conversation_its_file_can_be_imported_again(db, user):
    first = run(db, user, chat(0, 30)).conversation.id
    conversation_service.delete_conversation(db, user, first)

    result = run(db, user, chat(0, 30))

    assert (result.status, result.conversation.message_count) == ("created", 30)
    assert len(conversation_service.list_conversations(db, user)) == 1
    assert [row[:3] for row in history(db, user)] == [("created", None, result.conversation.id)]  # the old row went


# ---------- asking, and confirming ----------

def test_identical_looking_messages_ask_first_and_write_nothing(db, user):
    first = run(db, user, WITH_OK).conversation.id

    answer = run(db, user, NEWER_WITH_OK)

    assert (answer.status, answer.reason, answer.conversation.id) == ("needs_confirmation", "identical_looking", first)
    assert answer.file_hash == fingerprint(NEWER_WITH_OK)
    assert [m.content for m in answer.examples] == ["ok"]
    assert [(c.action, len(c.messages)) for c in answer.choices] == [
        ("append", 1), ("append_including_identical", 2), ("create_new", 0),
    ]
    assert len(stored(db, user, first)) == 30
    assert history(db, user)[-1] == ("needs_confirmation", "identical_looking", first, 32, 0, 1, 0, None)


def test_confirming_append_adds_the_safe_messages_only(db, user):
    first = run(db, user, WITH_OK).conversation.id

    result = confirm(db, user, NEWER_WITH_OK, run(db, user, NEWER_WITH_OK), "append")

    assert (result.status, result.reason, result.conversation.id) == ("appended", "identical_looking", first)
    assert stored(db, user, first)[-2:] == [(29, "ok"), (30, "message 30")]
    assert history(db, user)[-1] == ("appended", "identical_looking", first, 32, 1, 1, 0, 30)
    with pytest.raises(ConflictError, match="already been imported"):
        run(db, user, NEWER_WITH_OK)


def test_confirming_append_including_identical_adds_them_too(db, user):
    first = run(db, user, WITH_OK).conversation.id

    result = confirm(db, user, NEWER_WITH_OK, run(db, user, NEWER_WITH_OK), "append_including_identical")

    assert result.status == "appended"
    assert stored(db, user, first)[-3:] == [(29, "ok"), (30, "ok"), (31, "message 30")]
    assert history(db, user)[-1] == ("appended", "identical_looking", first, 32, 2, 0, 0, 30)


def test_confirming_create_new_imports_it_separately(db, user):
    first = run(db, user, WITH_OK).conversation.id

    result = confirm(db, user, NEWER_WITH_OK, run(db, user, NEWER_WITH_OK), "create_new")

    assert result.status == "created" and result.conversation.id != first
    assert result.conversation.message_count == 32
    assert history(db, user)[-1][:3] == ("created", "identical_looking", result.conversation.id)


def test_a_double_submitted_confirmation_is_refused_and_then_already_imported(db, user):
    first = run(db, user, WITH_OK).conversation.id
    answer = run(db, user, NEWER_WITH_OK)
    confirm(db, user, NEWER_WITH_OK, answer, "append")

    with pytest.raises(ConflictError, match="changed"):
        confirm(db, user, NEWER_WITH_OK, answer, "append")

    assert history(db, user)[-1][:3] == ("rejected", "situation_changed", first)
    assert len(stored(db, user, first)) == 31
    with pytest.raises(ConflictError, match="already been imported"):
        run(db, user, NEWER_WITH_OK)


def test_a_confirmation_for_another_file_is_refused_before_anything_else(db, user):
    first = run(db, user, WITH_OK).conversation.id
    answer = run(db, user, NEWER_WITH_OK)
    changed = NEWER_WITH_OK.replace("message 30", "message thirty")  # same reason and count

    with pytest.raises(ConflictError, match="not the file"):
        run(db, user, changed, action="append", expected_file_hash=answer.file_hash,
            expected_reason="identical_looking", conversation_id=first, expected_new_count=1)

    assert history(db, user)[-1][:3] == ("rejected", "file_changed", None)
    assert len(stored(db, user, first)) == 30


@pytest.mark.parametrize(
    "changes",
    [{"expected_reason": "one_sided"}, {"expected_new_count": 2}, {"action": "append_including_identical", "expected_new_count": 1}],
    ids=["other-reason", "other-count", "other-count-for-the-other-action"],
)
def test_a_confirmation_that_no_longer_matches_the_fresh_decision_is_409(db, user, changes):
    first = run(db, user, WITH_OK).conversation.id
    fields = {"action": "append", "expected_file_hash": fingerprint(NEWER_WITH_OK), "expected_reason": "identical_looking",
              "conversation_id": first, "expected_new_count": 1} | changes

    with pytest.raises(ConflictError, match="changed"):
        run(db, user, NEWER_WITH_OK, **fields)

    assert history(db, user)[-1][:3] == ("rejected", "situation_changed", first)
    assert len(stored(db, user, first)) == 30


def test_create_new_is_refused_once_the_file_continues_a_conversation(db, user):
    run(db, user, chat(100, 130))  # "Alex", with Alex and Sam: a possible match, but no run in common
    newer = chat(0, 10)
    answer = run(db, user, newer)
    assert (answer.reason, [c.action for c in answer.choices]) == ("possible_match", ["create_new"])
    start = chat(0, 8)  # meanwhile, in another tab, the start of the same chat is imported separately
    confirm(db, user, start, run(db, user, start), "create_new")

    with pytest.raises(ConflictError, match="changed"):
        confirm(db, user, newer, answer, "create_new")

    assert run(db, user, newer).status == "appended"  # what "check again" now shows and does


def test_explicit_append_to_a_missing_deleted_or_foreign_conversation_is_404(db, user):
    first = run(db, user, WITH_OK).conversation.id
    answer = run(db, user, NEWER_WITH_OK)
    bob = add_user(db, "bob@example.com")
    fields = {"action": "append", "expected_file_hash": answer.file_hash, "expected_reason": answer.reason,
              "expected_new_count": 1}

    for user_id, target in ((user, first + 1000), (bob, first)):
        with pytest.raises(NotFoundError, match="Conversation not found"):
            run(db, user_id, NEWER_WITH_OK, conversation_id=target, **fields)
    assert history(db, bob) == [("rejected", "conversation_not_found", None, None, None, None, None, None)]

    conversation_service.delete_conversation(db, user, first)
    with pytest.raises(NotFoundError):
        run(db, user, NEWER_WITH_OK, conversation_id=first, **fields)


def test_a_conversation_matched_in_several_places_names_none_and_the_user_picks(db, user):
    messages = tuple(Message(datetime(2026, 10, 10, 0, i), ("Alex", "Sam")[i % 2], f"message {i}") for i in range(30))
    copies = []
    for content_hash in ("a" * 64, "b" * 64):  # duplicates left over from before incremental imports
        copies.append(conversation_repository.add_conversation(
            db, user_id=user, title="Alex", original_filename="chat.txt", content_hash=content_hash,
            chat=ParsedChat(messages, "day_first", False, 0, ()),
        ).id)
    db.commit()

    answer = run(db, user, chat(0, 32))
    assert (answer.reason, answer.conversation) == ("multiple_conversations", None)
    assert history(db, user)[-1][:3] == ("needs_confirmation", "multiple_conversations", None)

    second = next(c for c in answer.choices if c.action == "append" and c.conversation.id == copies[1])
    result = run(db, user, chat(0, 32), action="append", expected_file_hash=answer.file_hash,
                 expected_reason=answer.reason, conversation_id=copies[1], expected_new_count=len(second.messages))
    assert (result.status, result.conversation.id) == ("appended", copies[1])
    assert len(stored(db, user, copies[0])) == 30


def test_dates_read_differently_are_appended_the_conversations_way_after_confirming(db, user):
    first = run(db, user, chat(0, 30, date="01/02/2026"), date_order="month_first").conversation.id
    newer = chat(0, 32, date="01/02/2026")  # 01/02 fits both readings; detected as day first

    answer = run(db, user, newer)
    assert (answer.reason, answer.choices[0].date_order) == ("date_order_differs", "month_first")
    result = confirm(db, user, newer, answer, "append")  # date_order stays as first sent: detected

    assert result.status == "appended"
    assert result.conversation.last_message_at == datetime(2026, 1, 2, 0, 31)  # 2 January, like the rest


# ---------- invalid requests ----------

@pytest.mark.parametrize(
    "fields",
    [
        {"expected_reason": "identical_looking"},  # confirmation fields without an action
        {"conversation_id": 1},
        {"action": "append", "expected_file_hash": "x", "expected_reason": "r", "conversation_id": 1},  # no count
        {"action": "append", "expected_reason": "r", "conversation_id": 1, "expected_new_count": 1},  # no hash
        {"action": "append_including_identical", "expected_file_hash": "x", "expected_reason": "r"},
        {"action": "create_new", "expected_file_hash": "x"},  # no reason
        {"action": "create_new", "expected_file_hash": "x", "expected_reason": "r", "conversation_id": 1},
        {"action": "create_new", "expected_file_hash": "x", "expected_reason": "r", "expected_new_count": 0},
        {"action": "merge", "expected_file_hash": "x", "expected_reason": "r"},
    ],
)
def test_invalid_field_combinations_are_rejected_and_recorded(db, user, fields):
    with pytest.raises(InvalidInputError):
        run(db, user, chat(0, 30), **fields)

    assert history(db, user) == [("rejected", "invalid_request", None, None, None, None, None, None)]
    assert conversation_service.list_conversations(db, user) == []


def test_invalid_files_are_recorded_with_what_is_known(db, user):
    with pytest.raises(InvalidInputError):
        run(db, user, "hello there", filename="notes.txt")
    with pytest.raises(InvalidInputError):
        run(db, user, chat(0, 3), filename="chat.pdf")
    with pytest.raises(PayloadTooLargeError):
        conversation_service.import_whatsapp_export(db, user_id=user, filename="big.txt", data=b"x" * (5 * 1024 * 1024 + 1))
    with pytest.raises(InvalidInputError):
        run(db, user, chat(0, 3), filename="x" * 300 + ".txt")

    rows = import_repository.list_batches(db, user, offset=0, limit=10)
    assert [(b.status, b.reason, b.original_filename, b.file_hash) for b, _ in reversed(rows)] == [
        ("rejected", "invalid_file", "notes.txt", fingerprint("hello there")),  # read, but no messages in it
        ("rejected", "invalid_file", "chat.pdf", None),
        ("rejected", "file_too_large", "big.txt", None),
        ("rejected", "invalid_file", None, None),  # a name too long to keep
    ]


# ---------- failures ----------

def failing(*args, **kwargs):
    raise RuntimeError("simulated failure")


def test_a_failed_append_writes_no_messages_and_records_the_failure(db, user, monkeypatch):
    first = run(db, user, chat(0, 30)).conversation.id
    real_append = conversation_repository.append_messages

    def append_then_fail(*args, **kwargs):
        real_append(*args, **kwargs)  # messages and counters are written...
        raise RuntimeError("simulated failure before commit")

    monkeypatch.setattr(conversation_repository, "append_messages", append_then_fail)

    with pytest.raises(RuntimeError):
        run(db, user, chat(0, 33))

    assert len(stored(db, user, first)) == 30
    assert conversation_repository.get_conversation(db, user, first).message_count == 30
    assert history(db, user)[-1] == ("failed", "error", first, 33, None, None, None, None)


def test_a_failure_record_for_a_conversation_deleted_meanwhile_is_kept_without_it(db, user, monkeypatch):
    first = run(db, user, chat(0, 30)).conversation.id

    def delete_then_fail(db, conversation, messages):
        db.rollback()
        conversation_repository.delete_conversation(db, user, conversation.id)  # e.g. another request
        db.commit()
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(conversation_repository, "append_messages", delete_then_fail)

    with pytest.raises(RuntimeError):
        run(db, user, chat(0, 33))

    assert history(db, user) == [("failed", "error", None, 33, None, None, None, None)]


def test_a_stale_message_count_is_refused_and_writes_nothing(db, user, monkeypatch):
    first = run(db, user, chat(0, 30)).conversation.id
    real_decide = continuity.decide

    def decide_then_someone_else_writes(*args, **kwargs):
        decision = real_decide(*args, **kwargs)
        db.execute(update(Conversation).values(message_count=31).execution_options(synchronize_session=False))
        return decision

    monkeypatch.setattr(continuity, "decide", decide_then_someone_else_writes)

    with pytest.raises(ConflictError, match="changed"):
        run(db, user, chat(0, 33))

    assert len(stored(db, user, first)) == 30
    assert conversation_repository.get_conversation(db, user, first).message_count == 30
    assert history(db, user)[-1][:3] == ("rejected", "situation_changed", first)


def test_a_history_that_cannot_be_written_never_replaces_the_answer(db, user, monkeypatch):
    run(db, user, WITH_OK)
    monkeypatch.setattr(import_repository, "add_batch", failing)

    with pytest.raises(InvalidInputError):
        run(db, user, "hello there")
    with pytest.raises(ConflictError, match="already been imported"):
        run(db, user, WITH_OK)
    assert run(db, user, NEWER_WITH_OK).status == "needs_confirmation"


def test_a_database_error_while_recording_is_rolled_back_and_logged(db, user, monkeypatch, caplog):
    def integrity_error(*args, **kwargs):
        raise IntegrityError("INSERT INTO import_batches ...", {}, Exception("simulated"))

    monkeypatch.setattr(import_repository, "add_batch", integrity_error)

    with pytest.raises(InvalidInputError):
        run(db, user, "hello there")

    assert "Could not record an import attempt" in caplog.text
    assert conversation_service.list_conversations(db, user) == []  # the session still works


# ---------- locking and history ----------

def test_imports_and_deletions_take_the_user_lock_before_reading(db, user, monkeypatch):
    calls = []
    for module, name in [(conversation_repository, "lock_user"), (import_repository, "find_completed"),
                         (continuity, "decide"), (conversation_repository, "delete_conversation")]:
        real = getattr(module, name)
        monkeypatch.setattr(module, name, lambda *a, _real=real, _name=name, **k: calls.append(_name) or _real(*a, **k))

    conversation_id = run(db, user, chat(0, 30)).conversation.id
    conversation_service.delete_conversation(db, user, conversation_id)

    assert calls == ["lock_user", "find_completed", "decide", "lock_user", "delete_conversation"]


def test_history_shows_only_the_users_own_attempts(db, user):
    bob = add_user(db, "bob@example.com")
    run(db, user, chat(0, 30))
    run(db, bob, chat(0, 30))
    with pytest.raises(InvalidInputError):
        run(db, bob, "hello there")

    alice_page = conversation_service.list_import_history(db, user, offset=0, limit=10)
    bob_page = conversation_service.list_import_history(db, bob, offset=0, limit=1)

    assert (alice_page.total, [(b.status, title) for b, title in alice_page.items]) == (1, [("created", "Alex")])
    assert (bob_page.total, [b.status for b, _ in bob_page.items]) == (2, ["rejected"])
