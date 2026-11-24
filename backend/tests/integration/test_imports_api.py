"""Incremental imports, confirmations and the import history through FastAPI, with real uploads."""

import pytest

from app.domain.imports import fingerprint
from app.services import conversation_service

FILENAME = "WhatsApp Chat with Alex.txt"


def line(minute, sender, text=None):
    hour, minute_of_hour = divmod(minute, 60)
    return f"10/10/2026, {hour:02d}:{minute_of_hour:02d} - {sender}: {text or f'message {minute}'}\n"


def chat(start, stop, *extra):
    return "".join(line(i, ("Alex", "Sam")[i % 2]) for i in range(start, stop)) + "".join(extra)


WITH_OK = chat(0, 29, line(29, "Sam", "ok"))
NEWER_WITH_OK = chat(0, 29, line(29, "Sam", "ok"), line(29, "Sam", "ok"), line(30, "Alex"))


def login(client, email):
    client.post("/api/register", json={"email": email, "username": email.split("@")[0], "password": "CorrectHorse1"})
    token = client.post("/api/login", json={"email": email, "password": "CorrectHorse1"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def upload(client, headers, text, filename=FILENAME, **fields):
    return client.post(
        "/api/conversations/import",
        files={"file": (filename, text.encode(), "text/plain")},
        data={name: str(value) for name, value in fields.items()},
        headers=headers,
    )


def confirm(client, headers, text, answer, action):
    """What the frontend sends for one of the choices of a needs_confirmation answer."""
    choice = next(c for c in answer["choices"] if c["action"] == action)
    fields = {"action": action, "expected_file_hash": answer["file_hash"], "expected_reason": answer["reason"]}
    if action != "create_new":
        fields |= {"conversation_id": choice["conversation"]["id"], "expected_new_count": choice["new_count"]}
    return upload(client, headers, text, **fields)


def history(client, headers, **params):
    return client.get("/api/imports", params=params, headers=headers)


@pytest.fixture
def alice(client):
    return login(client, "alice@example.com")


@pytest.fixture
def bob(client):
    return login(client, "bob@example.com")


# ---------- importing ----------

def test_created_is_201_and_appended_or_unchanged_are_200(client, alice):
    created = upload(client, alice, chat(0, 30))
    appended = upload(client, alice, chat(0, 33))
    unchanged = upload(client, alice, "exported again\n" + chat(0, 33))

    assert (created.status_code, created.json()["status"], created.json()["reason"]) == (201, "created", None)
    assert created.json()["counts"] == {
        "parsed": 30, "already_imported": None, "changed_in_history": None, "safe": None, "skipped": None,
    }
    conversation_id = created.json()["conversation"]["id"]
    assert (appended.status_code, appended.json()["status"]) == (200, "appended")
    assert appended.json()["conversation"]["id"] == conversation_id
    assert appended.json()["conversation"]["message_count"] == 33
    assert appended.json()["counts"] == {
        "parsed": 33, "already_imported": 30, "changed_in_history": 0, "safe": 3, "skipped": 0,
    }
    assert (unchanged.status_code, unchanged.json()["status"], unchanged.json()["reason"]) == (200, "unchanged", "no_new_messages")
    messages = client.get(f"/api/conversations/{conversation_id}/messages", headers=alice).json()
    assert [m["position"] for m in messages["items"]] == list(range(33))


def test_a_question_and_its_confirmation_through_the_form_fields(client, alice):
    conversation_id = upload(client, alice, WITH_OK).json()["conversation"]["id"]

    asked = upload(client, alice, NEWER_WITH_OK)

    assert asked.status_code == 200
    answer = asked.json()
    assert (answer["status"], answer["reason"], answer["file_hash"]) == (
        "needs_confirmation", "identical_looking", fingerprint(NEWER_WITH_OK),
    )
    assert answer["conversation"]["id"] == conversation_id
    assert answer["counts"] == {"parsed": 32, "already_imported": 30, "changed_in_history": 0, "safe": 1, "skipped": 1}
    assert answer["identical_examples"] == [{"sent_at": "2026-10-10T00:29:00", "sender": "Sam", "content": "ok"}]
    alex = {"id": conversation_id, "title": "Alex"}
    assert answer["choices"] == [
        {"action": "append", "conversation": alex, "date_order": "day_first", "new_count": 1, "skipped_count": 1},
        {"action": "append_including_identical", "conversation": alex, "date_order": "day_first", "new_count": 2, "skipped_count": 0},
        {"action": "create_new", "conversation": None, "date_order": None, "new_count": None, "skipped_count": None},
    ]

    confirmed = confirm(client, alice, NEWER_WITH_OK, answer, "append")
    assert (confirmed.status_code, confirmed.json()["status"], confirmed.json()["reason"]) == (200, "appended", "identical_looking")
    assert confirmed.json()["conversation"]["message_count"] == 31

    again = confirm(client, alice, NEWER_WITH_OK, answer, "append")  # e.g. a double click
    assert (again.status_code, again.json()) == (409, {"detail": conversation_service.SITUATION_CHANGED})
    checked_again = upload(client, alice, NEWER_WITH_OK)
    assert (checked_again.status_code, checked_again.json()) == (409, {"detail": conversation_service.ALREADY_IMPORTED})


def test_create_new_through_the_form_fields_is_201(client, alice):
    upload(client, alice, WITH_OK)

    created = confirm(client, alice, NEWER_WITH_OK, upload(client, alice, NEWER_WITH_OK).json(), "create_new")

    assert (created.status_code, created.json()["status"], created.json()["reason"]) == (201, "created", "identical_looking")
    assert len(client.get("/api/conversations", headers=alice).json()) == 2


def test_a_confirmation_with_another_file_is_409(client, alice):
    upload(client, alice, WITH_OK)
    answer = upload(client, alice, NEWER_WITH_OK).json()

    response = confirm(client, alice, NEWER_WITH_OK + line(31, "Sam"), answer, "append")

    assert (response.status_code, response.json()) == (409, {"detail": conversation_service.FILE_CHANGED})


def test_a_confirmation_naming_another_users_conversation_is_404(client, alice, bob):
    conversation_id = upload(client, alice, WITH_OK).json()["conversation"]["id"]
    fields = {"action": "append", "expected_file_hash": fingerprint(NEWER_WITH_OK), "expected_reason": "identical_looking",
              "conversation_id": conversation_id, "expected_new_count": 1}

    response = upload(client, bob, NEWER_WITH_OK, **fields)

    assert (response.status_code, response.json()) == (404, {"detail": "Conversation not found."})
    assert [item["conversation"] for item in history(client, bob).json()["items"]] == [None]


@pytest.mark.parametrize(
    "fields",
    [
        {"expected_reason": "identical_looking"},
        {"action": "create_new", "expected_file_hash": "x"},
        {"action": "create_new", "expected_file_hash": "x", "expected_reason": "possible_match", "conversation_id": 1},
        {"action": "append", "expected_file_hash": "x", "expected_reason": "one_sided", "conversation_id": 1},
    ],
)
def test_confirmation_fields_that_do_not_fit_together_are_422_and_recorded(client, alice, fields):
    response = upload(client, alice, chat(0, 30), **fields)

    assert response.status_code == 422
    assert isinstance(response.json()["detail"], str)
    assert [(i["status"], i["reason"]) for i in history(client, alice).json()["items"]] == [("rejected", "invalid_request")]
    assert client.get("/api/conversations", headers=alice).json() == []


@pytest.mark.parametrize(
    "fields",
    [{"action": "merge"}, {"expected_reason": "whatever"}, {"conversation_id": "abc"}, {"expected_new_count": -1}],
)
def test_malformed_confirmation_fields_are_fastapi_validation_errors(client, alice, fields):
    response = upload(client, alice, chat(0, 30), **fields)

    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)


# ---------- history ----------

def test_history_lists_the_users_own_attempts_newest_first(client, alice, bob):
    conversation_id = upload(client, alice, WITH_OK).json()["conversation"]["id"]
    upload(client, alice, NEWER_WITH_OK)
    upload(client, alice, "hello there", filename="notes.txt")
    upload(client, bob, chat(0, 5), filename="WhatsApp Chat with Kim.txt")

    response = history(client, alice)

    assert response.status_code == 200
    body = response.json()
    assert (body["total"], body["offset"], body["limit"]) == (3, 0, 50)
    newest, middle, oldest = body["items"]
    assert set(newest) == {
        "id", "created_at", "original_filename", "conversation", "status", "reason",
        "parsed_count", "added_count", "skipped_count", "changed_count",
    }
    assert [(i["status"], i["reason"], i["original_filename"]) for i in body["items"]] == [
        ("rejected", "invalid_file", "notes.txt"),
        ("needs_confirmation", "identical_looking", FILENAME),
        ("created", None, FILENAME),
    ]
    assert (newest["conversation"], middle["conversation"]) == (None, {"id": conversation_id, "title": "Alex"})
    assert (middle["parsed_count"], middle["added_count"], middle["skipped_count"], middle["changed_count"]) == (32, 0, 1, 0)
    assert (oldest["parsed_count"], oldest["added_count"]) == (30, 30)
    assert [i["status"] for i in history(client, bob).json()["items"]] == ["created"]


def test_history_does_not_contain_message_text(client, alice):
    secret = "SECRET-MESSAGE-TEXT-77c1"
    upload(client, alice, chat(0, 29, line(29, "Sam", secret)))
    upload(client, alice, chat(0, 29, line(29, "Sam", secret), line(29, "Sam", secret)))  # asks: identical-looking

    assert secret not in history(client, alice).text


def test_history_pages(client, alice):
    for i in range(3):
        upload(client, alice, "hello there", filename=f"notes-{i}.txt")

    page = history(client, alice, offset=1, limit=1).json()

    assert (page["total"], [i["original_filename"] for i in page["items"]]) == (3, ["notes-1.txt"])
    assert history(client, alice, limit=200).status_code == 200
    for bad in ({"limit": 201}, {"limit": 0}, {"offset": -1}):
        assert history(client, alice, **bad).status_code == 422


def test_history_needs_a_token(client):
    response = client.get("/api/imports")

    assert (response.status_code, response.json()) == (401, {"detail": "Not authenticated"})
