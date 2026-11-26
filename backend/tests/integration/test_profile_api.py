"""Profile endpoints through FastAPI: status codes, validation and bodies (in-memory SQLite). The
longest participant name and the races between requests use concurrent_db: file-based SQLite by
default, PostgreSQL with -m postgres."""

import random
import sqlite3
import string
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_db
from app.infrastructure import conversation_repository, database, profile_repository
from app.infrastructure.models import Participant, ProfileFact
from app.main import app
from app.services import profile_service

FACT_FIELDS = {
    "id", "participant_id", "source", "category", "setting", "statement", "status", "metric", "method", "value",
    "sample", "basis_message_count", "created_at", "updated_at", "has_history",
}
PROFILE_FIELDS = {"conversation", "participant", "participants", "measurement", "measured_facts", "notes"}
MEASUREMENT_FIELDS = {"message_count", "measured_message_count", "method", "out_of_date"}
NOTE = {"category": "communication_preference", "setting": "online", "statement": "Prefers texting"}


def chat(days: int) -> str:
    """Alex and Sam, three messages a day; from 12 days on both qualify for all four metrics."""
    lines = []
    for n in range(days):
        t = datetime(2026, 10, 13, 9, 0) + timedelta(days=n)
        lines += [f"{t:%d/%m/%Y}, 09:00 - Alex: {'x' * 10}", f"{t:%d/%m/%Y}, 09:02 - Sam: {'y' * 20}",
                  f"{t:%d/%m/%Y}, 09:05 - Alex: {'z' * 5}"]
    return "\n".join(lines) + "\n"


def login(client, email="alice@example.com"):
    client.post("/api/register", json={"email": email, "username": email.split("@")[0], "password": "CorrectHorse1"})
    token = client.post("/api/login", json={"email": email, "password": "CorrectHorse1"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def upload(client, headers, days=12, extra="") -> int:
    response = client.post(
        "/api/conversations/import",
        files={"file": ("WhatsApp Chat with Sam.txt", (chat(days) + extra).encode(), "text/plain")}, headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()["conversation"]["id"]


def participant_ids(client, headers, cid) -> dict[str, int]:
    return {p["name"]: p["id"] for p in client.get(f"/api/conversations/{cid}", headers=headers).json()["participants"]}


def add_fact(client, headers, cid, pid=None, **fields):
    path = f"/api/conversations/{cid}/profile/facts" if pid is None else f"/api/conversations/{cid}/participants/{pid}/profile/facts"
    response = client.post(path, json=NOTE | fields, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def fact_url(cid, fid, *rest):
    return "/".join([f"/api/conversations/{cid}/profile-facts/{fid}", *rest])


@pytest.fixture
def alice(client):
    return login(client)


@pytest.fixture
def cid(client, alice):
    return upload(client, alice)


# ---------- participants and "You are" ----------

def test_you_are_is_saved_and_returned_with_the_participants(client, alice, cid):
    ids = participant_ids(client, alice, cid)

    saved = client.patch(f"/api/conversations/{cid}/participants/{ids['Sam']}", json={"is_self": True}, headers=alice)

    assert saved.status_code == 200
    assert [(p["name"], p["is_self"]) for p in saved.json()] == [("Alex", False), ("Sam", True)]
    detail = client.get(f"/api/conversations/{cid}", headers=alice).json()
    assert [(p["id"], p["name"], p["message_count"], p["is_self"]) for p in detail["participants"]] == [
        (ids["Alex"], "Alex", 24, False), (ids["Sam"], "Sam", 12, True),
    ]
    switched = client.patch(f"/api/conversations/{cid}/participants/{ids['Alex']}", json={"is_self": True}, headers=alice)
    assert [p["is_self"] for p in switched.json()] == [True, False]
    cleared = client.patch(f"/api/conversations/{cid}/participants/{ids['Alex']}", json={"is_self": False}, headers=alice)
    assert [p["is_self"] for p in cleared.json()] == [False, False]


@pytest.mark.parametrize("body", [{"is_self": "yes"}, {"is_self": 1}, {"is_self": None}, {}, {"is_self": True, "name": "x"}])
def test_you_are_takes_exactly_a_boolean(client, alice, cid, body):
    sam = participant_ids(client, alice, cid)["Sam"]

    response = client.patch(f"/api/conversations/{cid}/participants/{sam}", json=body, headers=alice)

    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)


def test_you_are_for_an_unknown_participant_or_another_users_conversation_is_a_404(client, alice, cid):
    bob = login(client, "bob@example.com")
    bobs = upload(client, bob)
    bobs_sam = participant_ids(client, bob, bobs)["Sam"]

    unknown = client.patch(f"/api/conversations/{cid}/participants/{bobs_sam}", json={"is_self": True}, headers=alice)
    not_yours = client.patch(f"/api/conversations/{bobs}/participants/{bobs_sam}", json={"is_self": True}, headers=alice)

    assert (unknown.status_code, unknown.json()) == (404, {"detail": "Participant not found."})
    assert (not_yours.status_code, not_yours.json()) == (404, {"detail": "Conversation not found."})


def test_a_sender_over_2000_utf8_bytes_is_listed_without_a_profile(client, alice):
    over_limit = "é" * 1000 + "x"  # 2,001 bytes of UTF-8, though only 1,001 characters
    cid = upload(client, alice, days=2, extra=f"15/10/2026, 10:00 - {over_limit}: hi\n")
    expected = {"id": None, "name": over_limit, "message_count": 1, "is_self": False}

    detail = client.get(f"/api/conversations/{cid}", headers=alice).json()["participants"]
    assert [(p["name"], p["message_count"], type(p["id"])) for p in detail[:2]] == [("Alex", 4, int), ("Sam", 2, int)]
    assert detail[2:] == [expected]
    saved = client.patch(f"/api/conversations/{cid}/participants/{detail[1]['id']}", json={"is_self": True}, headers=alice)
    assert saved.status_code == 200
    assert [p["is_self"] for p in saved.json()[:2]] == [False, True] and saved.json()[2:] == [expected]
    assert client.get(f"/api/conversations/{cid}/profile", headers=alice).json()["participants"] == saved.json()
    refreshed = client.post(f"/api/conversations/{cid}/profile/measured-facts/refresh", headers=alice).json()
    assert (refreshed["measured_message_count"], refreshed["out_of_date"]) == (7, False)  # its message is counted


def test_the_longest_name_with_a_profile_fits_postgresqls_unique_index(concurrent_db):
    """Run on PostgreSQL by -m postgres: an index entry holds at most 2,704 bytes, and the longest name
    that gets a record must fit even when it does not compress (random letters and digits)."""
    rng = random.Random(0)
    symbols = string.ascii_letters + string.digits
    longest = "".join(rng.choices(symbols, k=profile_service.MAX_PARTICIPANT_NAME_BYTES))
    over = "".join(rng.choices(symbols, k=profile_service.MAX_PARTICIPANT_NAME_BYTES + 1))
    client = TestClient(app)
    headers = login(client)
    cid = upload(client, headers, days=2, extra=f"15/10/2026, 10:00 - {longest}: a\n15/10/2026, 10:01 - {over}: b\n")

    participants = client.get(f"/api/conversations/{cid}", headers=headers).json()["participants"]

    assert {p["name"]: p["id"] is None for p in participants} == {"Alex": False, "Sam": False, longest: False, over: True}
    with concurrent_db() as db:
        assert db.scalar(select(Participant.id).where(Participant.sender == longest)) is not None


# ---------- profiles and measured facts ----------

def test_a_profile_lists_measured_facts_and_notes_once_refreshed(client, alice, cid):
    sam = participant_ids(client, alice, cid)["Sam"]
    before = client.get(f"/api/conversations/{cid}/participants/{sam}/profile", headers=alice).json()
    assert set(before) == PROFILE_FIELDS and set(before["measurement"]) == MEASUREMENT_FIELDS
    assert before["measurement"] == {"message_count": 36, "measured_message_count": None, "method": 1, "out_of_date": True}
    assert before["measured_facts"] == []

    refreshed = client.post(f"/api/conversations/{cid}/profile/measured-facts/refresh", headers=alice)
    assert (refreshed.status_code, refreshed.json()) == (
        200, {"message_count": 36, "measured_message_count": 36, "method": 1, "out_of_date": False},
    )

    profile = client.get(f"/api/conversations/{cid}/participants/{sam}/profile", headers=alice).json()
    assert profile["conversation"] == {"id": cid, "title": "Sam"}
    assert (profile["participant"]["name"], [p["name"] for p in profile["participants"]]) == ("Sam", ["Alex", "Sam"])
    facts = profile["measured_facts"]
    assert [set(f) for f in facts] == [FACT_FIELDS] * 4
    assert [(f["metric"], f["value"], f["statement"]) for f in facts] == [
        ("message_share", 33, "Sent 33% of the messages."),
        ("typical_length", 20, "Typical message length: 20 characters (median)."),
        ("sessions_started", 0, "Started 0% of interaction sessions."),
        ("reply_time", 2, "Median reply time: 2 minutes."),
    ]
    assert facts[3]["sample"] == {
        "valid_replies": 12, "median_seconds": 120, "excluded_over_limit": 0, "excluded_negative": 0,
        "limit_seconds": 43200,
    }
    assert {(f["source"], f["status"], f["method"], f["basis_message_count"]) for f in facts} == {("chat_observed", "active", 1, 36)}
    again = client.post(f"/api/conversations/{cid}/profile/measured-facts/refresh", headers=alice)
    assert again.json()["out_of_date"] is False  # nothing more to do


def test_the_relationship_profile_has_notes_but_no_measured_facts(client, alice, cid):
    client.post(f"/api/conversations/{cid}/profile/measured-facts/refresh", headers=alice)
    note = add_fact(client, alice, cid, statement="We met at university", category="relationship_context")

    profile = client.get(f"/api/conversations/{cid}/profile", headers=alice).json()

    assert (profile["participant"], profile["measured_facts"]) == (None, [])
    assert [n["id"] for n in profile["notes"]] == [note["id"]]
    assert note["participant_id"] is None


def test_an_unknown_participant_profile_is_a_404(client, alice, cid):
    response = client.get(f"/api/conversations/{cid}/participants/999/profile", headers=alice)

    assert (response.status_code, response.json()) == (404, {"detail": "Participant not found."})


# ---------- notes ----------

def test_a_note_is_added_edited_with_history_and_deleted(client, alice, cid):
    sam = participant_ids(client, alice, cid)["Sam"]
    first = add_fact(client, alice, cid, sam)
    assert set(first) == FACT_FIELDS
    assert (first["participant_id"], first["source"], first["status"], first["has_history"], first["metric"]) == (
        sam, "user_provided", "active", False, None,
    )

    edited = client.patch(fact_url(cid, first["id"]), json={"statement": "Prefers calls"}, headers=alice)
    assert edited.status_code == 200
    new = edited.json()
    assert (new["statement"], new["setting"], new["has_history"]) == ("Prefers calls", "online", True)
    history = client.get(fact_url(cid, new["id"], "history"), headers=alice)
    assert (history.status_code, [v["id"] for v in history.json()]) == (200, [new["id"], first["id"]])
    assert [v["status"] for v in history.json()] == ["active", "superseded"]
    unchanged = client.patch(fact_url(cid, new["id"]), json={"statement": "  Prefers calls "}, headers=alice)
    assert (unchanged.status_code, unchanged.json()["id"]) == (200, new["id"])  # trimmed, so nothing changed

    stale_edit = client.patch(fact_url(cid, first["id"]), json={"statement": "Old tab"}, headers=alice)
    stale_delete = client.delete(fact_url(cid, first["id"]), headers=alice)
    assert (stale_edit.status_code, stale_edit.json()) == (409, {"detail": profile_service.FACT_CHANGED})
    assert stale_delete.status_code == 409

    deleted = client.delete(fact_url(cid, new["id"]), headers=alice)
    assert (deleted.status_code, deleted.content) == (204, b"")
    gone = client.get(fact_url(cid, first["id"], "history"), headers=alice)
    assert (gone.status_code, gone.json()) == (404, {"detail": "Note not found."})
    assert client.get(f"/api/conversations/{cid}/participants/{sam}/profile", headers=alice).json()["notes"] == []


@pytest.mark.parametrize("body", [
    {"category": "background", "setting": "general"},  # no statement
    NOTE | {"statement": "   "},
    NOTE | {"statement": "x" * 501},
    NOTE | {"category": "interpretation"},
    NOTE | {"setting": "phone"},
    NOTE | {"participant_id": 1},
    NOTE | {"source": "chat_observed"},
])
def test_a_new_note_is_validated(client, alice, cid, body):
    response = client.post(f"/api/conversations/{cid}/profile/facts", json=body, headers=alice)

    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)


def test_a_statement_is_trimmed_and_may_have_500_characters(client, alice, cid):
    trimmed = add_fact(client, alice, cid, statement="  Lives in Lisbon \n")
    longest = add_fact(client, alice, cid, statement="é" * 500)

    assert trimmed["statement"] == "Lives in Lisbon"
    assert len(longest["statement"]) == 500


@pytest.mark.parametrize("field, value", [
    ("participant_id", 1), ("source", "chat_observed"), ("metric", "message_share"), ("conversation_id", 2),
    ("data", {"value": 1}), ("basis_message_count", 3), ("status", "retired"), ("statement", None),
    ("category", None),
])
def test_an_edit_may_change_only_the_statement_category_and_setting(client, alice, cid, field, value):
    note = add_fact(client, alice, cid)

    response = client.patch(fact_url(cid, note["id"]), json={"statement": "Prefers calls", field: value}, headers=alice)

    assert response.status_code == 422
    history = client.get(fact_url(cid, note["id"], "history"), headers=alice).json()
    assert [(v["id"], v["statement"]) for v in history] == [(note["id"], "Prefers texting")]


def test_measured_facts_cannot_be_edited_or_deleted_over_http(client, alice, cid):
    client.post(f"/api/conversations/{cid}/profile/measured-facts/refresh", headers=alice)
    sam = participant_ids(client, alice, cid)["Sam"]
    share = client.get(f"/api/conversations/{cid}/participants/{sam}/profile", headers=alice).json()["measured_facts"][0]

    edit = client.patch(fact_url(cid, share["id"]), json={"statement": "Talks a lot"}, headers=alice)
    delete = client.delete(fact_url(cid, share["id"]), headers=alice)

    assert (edit.status_code, edit.json()) == (422, {"detail": profile_service.MEASURED_READ_ONLY})
    assert (delete.status_code, delete.json()) == (422, {"detail": profile_service.MEASURED_READ_ONLY})
    history = client.get(fact_url(cid, share["id"], "history"), headers=alice).json()
    assert [v["statement"] for v in history] == ["Sent 33% of the messages."]


def test_another_users_conversation_looks_missing_on_every_route(client, alice, cid):
    sam = participant_ids(client, alice, cid)["Sam"]
    note = add_fact(client, alice, cid, sam)
    bob = login(client, "bob@example.com")
    requests = [
        ("get", f"/api/conversations/{cid}/profile", None),
        ("get", f"/api/conversations/{cid}/participants/{sam}/profile", None),
        ("post", f"/api/conversations/{cid}/profile/facts", NOTE),
        ("post", f"/api/conversations/{cid}/participants/{sam}/profile/facts", NOTE),
        ("patch", fact_url(cid, note["id"]), {"statement": "x"}),
        ("delete", fact_url(cid, note["id"]), None),
        ("get", fact_url(cid, note["id"], "history"), None),
        ("post", f"/api/conversations/{cid}/profile/measured-facts/refresh", None),
        ("patch", f"/api/conversations/{cid}/participants/{sam}", {"is_self": True}),
    ]

    for method, path, body in requests:
        response = client.request(method, path, json=body, headers=bob)
        assert response.status_code == 404, (method, path)
        assert response.json()["detail"] in ("Conversation not found.", "Participant not found."), path
        assert client.request(method, path, json=body).status_code == 401  # and none without a token
    assert client.get(fact_url(cid, note["id"], "history"), headers=alice).status_code == 200  # untouched


# ---------- races (file-based SQLite and PostgreSQL) ----------

@pytest.fixture
def race(concurrent_db):
    """A signed-in client on concurrent_db, with Alex & Sam's conversation and their records."""
    client = TestClient(app)
    headers = login(client)
    conversation_id = upload(client, headers)
    ids = participant_ids(client, headers, conversation_id)
    return client, headers, conversation_id, ids


def stored_facts(session_factory, conversation_id):
    with session_factory() as db:
        return [tuple(row) for row in db.execute(
            select(ProfileFact.id, ProfileFact.status, ProfileFact.superseded_by_id, ProfileFact.statement)
            .where(ProfileFact.conversation_id == conversation_id).order_by(ProfileFact.id)
        )]


class FirstHolder:
    """Wraps lock_user: the first request to get the lock sets `held` and keeps it `hold` seconds,
    so a request sent once `held` is set queues on the lock behind it."""

    def __init__(self, monkeypatch, hold=0.5):
        self.held = threading.Event()
        real = conversation_repository.lock_user

        def lock(db, user_id):
            real(db, user_id)
            if not self.held.is_set():  # only one request is ever past the lock, so this check cannot race
                self.held.set()
                time.sleep(hold)

        monkeypatch.setattr(conversation_repository, "lock_user", lock)


def one_after_the_other(gate, first, second):
    with ThreadPoolExecutor(max_workers=2) as pool:
        earlier = pool.submit(first)
        assert gate.held.wait(10)
        later = pool.submit(second)
        return earlier.result(15), later.result(15)


def test_two_simultaneous_edits_of_one_fact_save_exactly_one_successor(concurrent_db, monkeypatch):
    client = TestClient(app)
    headers = login(client)
    cid = upload(client, headers)
    fact = add_fact(client, headers, cid, statement="Prefers texting")
    url = f"/api/conversations/{cid}/profile-facts/{fact['id']}"

    both = threading.Barrier(2, timeout=10)  # both edits reach the lock together
    past_lock = threading.Barrier(2, timeout=0.5)  # fills only if both get past the lock at once
    real_lock, real_add = conversation_repository.lock_user, profile_repository.add_successor
    inserts = []

    def meet_then_lock(db, user_id):
        both.wait()
        real_lock(db, user_id)
        try:
            past_lock.wait()  # the holder waits 0.5 s here, so the other edit is queued on the lock
        except threading.BrokenBarrierError:
            pass

    def counted_add(*args, **kwargs):
        inserts.append(1)
        return real_add(*args, **kwargs)

    monkeypatch.setattr(conversation_repository, "lock_user", meet_then_lock)
    monkeypatch.setattr(profile_repository, "add_successor", counted_add)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(
            lambda text: client.patch(url, headers=headers, json={"statement": text}),
            ["Prefers voice notes", "Prefers calls"],
        ))

    assert sorted(r.status_code for r in responses) == [200, 409]
    won = next(r.json() for r in responses if r.status_code == 200)
    assert next(r.json() for r in responses if r.status_code == 409) == {"detail": profile_service.FACT_CHANGED}
    assert past_lock.broken  # the two edits were never past the lock together
    assert len(inserts) == 1  # the loser re-read a superseded fact and wrote nothing
    with concurrent_db() as db:
        rows = db.execute(
            select(ProfileFact.id, ProfileFact.status, ProfileFact.superseded_by_id, ProfileFact.statement)
            .where(ProfileFact.conversation_id == cid).order_by(ProfileFact.id)
        ).all()
    assert rows == [  # exactly one successor, no stray or second active row
        (fact["id"], "superseded", won["id"], "Prefers texting"),
        (won["id"], "active", None, won["statement"]),
    ]


def test_two_edits_that_skip_the_lock_still_save_exactly_one_successor(concurrent_db, race, monkeypatch):
    client, headers, cid, _ = race
    fact = add_fact(client, headers, cid)
    both = threading.Barrier(2, timeout=10)
    real_add = profile_repository.add_successor
    inserts = []

    def insert_together(*args, **kwargs):  # both read the fact as current before either writes
        inserts.append(1)
        both.wait()
        return real_add(*args, **kwargs)

    monkeypatch.setattr(conversation_repository, "lock_user", lambda db, user_id: None)
    monkeypatch.setattr(profile_repository, "add_successor", insert_together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(
            lambda text: client.patch(fact_url(cid, fact["id"]), headers=headers, json={"statement": text}),
            ["Prefers voice notes", "Prefers calls"],
        ))

    assert sorted(r.status_code for r in responses) == [200, 409]
    assert len(inserts) == 2  # both inserted a successor; the conditional update rolled one back
    won = next(r.json() for r in responses if r.status_code == 200)
    assert stored_facts(concurrent_db, cid) == [
        (fact["id"], "superseded", won["id"], "Prefers texting"), (won["id"], "active", None, won["statement"]),
    ]


@pytest.mark.parametrize("first", ["edit", "delete"])
def test_an_edit_and_a_delete_of_the_same_version(concurrent_db, race, monkeypatch, first):
    client, headers, cid, _ = race
    fact = add_fact(client, headers, cid)
    send = {
        "edit": lambda: client.patch(fact_url(cid, fact["id"]), headers=headers, json={"statement": "Prefers calls"}),
        "delete": lambda: client.delete(fact_url(cid, fact["id"]), headers=headers),
    }
    second = "delete" if first == "edit" else "edit"

    earlier, later = one_after_the_other(FirstHolder(monkeypatch), send[first], send[second])

    if first == "edit":  # the delete named the version the edit replaced: history intact
        assert (earlier.status_code, later.status_code) == (200, 409)
        new = earlier.json()["id"]
        assert stored_facts(concurrent_db, cid) == [
            (fact["id"], "superseded", new, "Prefers texting"), (new, "active", None, "Prefers calls"),
        ]
    else:  # the edit named a deleted version: no new row
        assert (earlier.status_code, later.status_code) == (204, 409)
        assert stored_facts(concurrent_db, cid) == []
    assert later.json() == {"detail": profile_service.FACT_CHANGED}


def test_two_deletes_of_the_same_note(concurrent_db, race, monkeypatch):
    client, headers, cid, _ = race
    fact = add_fact(client, headers, cid)
    delete = lambda: client.delete(fact_url(cid, fact["id"]), headers=headers)  # noqa: E731

    earlier, later = one_after_the_other(FirstHolder(monkeypatch), delete, delete)

    assert (earlier.status_code, later.status_code) == (204, 409)
    assert stored_facts(concurrent_db, cid) == []


def test_two_you_are_changes_at_once_leave_exactly_one(concurrent_db, race, monkeypatch):
    client, headers, cid, ids = race
    both = threading.Barrier(2, timeout=10)
    past_lock = threading.Barrier(2, timeout=0.5)
    real_lock = conversation_repository.lock_user

    def meet_then_lock(db, user_id):
        both.wait()
        real_lock(db, user_id)
        try:
            past_lock.wait()
        except threading.BrokenBarrierError:
            pass

    monkeypatch.setattr(conversation_repository, "lock_user", meet_then_lock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(
            lambda pid: client.patch(f"/api/conversations/{cid}/participants/{pid}", json={"is_self": True}, headers=headers),
            [ids["Alex"], ids["Sam"]],
        ))

    assert [r.status_code for r in responses] == [200, 200]
    assert past_lock.broken  # one waited for the other
    for response, chosen in zip(responses, ["Alex", "Sam"]):  # each saw its own choice as the only one
        assert [p["name"] for p in response.json() if p["is_self"]] == [chosen]
    with concurrent_db() as db:
        assert len(db.scalars(select(Participant.id).where(Participant.is_self)).all()) == 1


def test_two_refreshes_at_once_write_one_set_of_facts(concurrent_db, race, monkeypatch):
    client, headers, cid, _ = race
    both = threading.Barrier(2, timeout=10)
    real_lock, real_add = conversation_repository.lock_user, profile_repository.add_fact
    added = []

    def meet_then_lock(db, user_id):  # both measured the messages before either took the lock
        both.wait()
        real_lock(db, user_id)

    def counted_add(*args, **fields):
        added.append(fields["metric"])
        return real_add(*args, **fields)

    monkeypatch.setattr(conversation_repository, "lock_user", meet_then_lock)
    monkeypatch.setattr(profile_repository, "add_fact", counted_add)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(
            lambda _: client.post(f"/api/conversations/{cid}/profile/measured-facts/refresh", headers=headers), range(2)
        ))

    assert [(r.status_code, r.json()["out_of_date"]) for r in responses] == [(200, False), (200, False)]
    assert len(added) == 8  # 4 metrics for each of 2 people, written once
    assert [status for _, status, _, _ in stored_facts(concurrent_db, cid)] == ["active"] * 8


@pytest.mark.parametrize("first", ["refresh", "delete"])
def test_a_refresh_racing_a_conversation_delete_never_fails(concurrent_db, race, monkeypatch, first):
    client, headers, cid, _ = race
    send = {
        "refresh": lambda: client.post(f"/api/conversations/{cid}/profile/measured-facts/refresh", headers=headers),
        "delete": lambda: client.delete(f"/api/conversations/{cid}", headers=headers),
    }

    earlier, later = one_after_the_other(FirstHolder(monkeypatch), send[first], send["delete" if first == "refresh" else "refresh"])

    if first == "refresh":
        assert (earlier.status_code, later.status_code) == (200, 204)
    else:
        assert (earlier.status_code, later.status_code) == (204, 404)
    with concurrent_db() as db:
        assert db.scalars(select(ProfileFact.id)).all() == [] and db.scalars(select(Participant.id)).all() == []


# ---------- a busy SQLite lock ----------

@pytest.fixture
def busy_sqlite(sqlite_file):
    """The app on file-based SQLite with a 0.1 s busy timeout, and a fact to edit."""
    engine = sqlite_file(timeout=0.1)
    factory = sessionmaker(bind=engine, autoflush=False)

    def override_get_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)
    headers = login(client)
    cid = upload(client, headers)
    fact = add_fact(client, headers, cid)
    yield client, headers, cid, fact, engine.url.database, factory
    app.dependency_overrides.clear()


@pytest.mark.parametrize("other_connection", ["writes", "reads"])
def test_an_edit_while_sqlite_stays_busy_is_a_409_and_writes_nothing(busy_sqlite, other_connection):
    client, headers, cid, fact, path, factory = busy_sqlite
    other = sqlite3.connect(path, isolation_level=None)
    if other_connection == "writes":
        other.execute("BEGIN IMMEDIATE")  # the edit cannot take the write lock
    else:
        other.execute("BEGIN")
        other.execute("SELECT * FROM profile_facts").fetchall()  # the edit cannot commit
    try:
        response = client.patch(fact_url(cid, fact["id"]), headers=headers, json={"statement": "Prefers calls"})
    finally:
        other.execute("ROLLBACK")
        other.close()

    assert (response.status_code, response.json()) == (409, {"detail": database.BUSY})
    assert stored_facts(factory, cid) == [(fact["id"], "active", None, "Prefers texting")]
