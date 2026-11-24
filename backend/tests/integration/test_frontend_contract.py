"""The exact calls frontend/src/App.tsx makes, and the fields and types it reads back."""

from app.domain.imports import fingerprint

CHAT = (
    "10/10/2026, 9:00 AM - Jamie: Hi\n"
    "10/10/2026, 9:15 AM - Taylor: Yes!\n"
)


def test_register_login_restore_session_and_analyze(client):
    email = "jamie@example.com"

    # handleAuth (register): username is the email local part; only `detail` is read on error.
    registered = client.post(
        "/api/register",
        json={"email": email, "username": email.split("@")[0], "password": "CorrectHorse1"},
    )
    assert registered.status_code == 201

    # handleAuth (login): reads result.user and result.access_token.
    login = client.post("/api/login", json={"email": email, "password": "CorrectHorse1"})
    assert login.status_code == 200
    token = login.json()["access_token"]
    assert isinstance(token, str) and token
    user = login.json()["user"]
    assert isinstance(user["id"], int) and isinstance(user["email"], str) and isinstance(user["username"], str)

    headers = {"Authorization": f"Bearer {token}"}

    # restoreSession: GET /api/me must return the AuthUser shape.
    me = client.get("/api/me", headers=headers)
    assert me.status_code == 200
    assert me.json() == user

    # handleAnalyze: reads every AnalysisResult field.
    analysis = client.post(
        "/api/analyze",
        json={"conversation": CHAT, "user_name": "Jamie"},
        headers={"Content-Type": "application/json", **headers},
    )
    assert analysis.status_code == 200
    body = analysis.json()
    for field in ("observation", "interpretation", "suggested_next_step"):
        assert isinstance(body[field], str)
    assert isinstance(body["is_demo"], bool)
    assert isinstance(body["parsed_message_count"], int)
    assert body["reply_details"] == [{"from": "Taylor", "to": "Jamie", "minutes": 15.0}]
    assert body["reply_times"] == [15.0]
    assert body["average_reply_time_minutes"] == 15.0


def test_auth_errors_have_a_string_detail_for_the_frontend(client, register):
    register()

    for response in (
        register(),  # duplicate email
        register(email="new@example.com", username=" a "),
        client.post("/api/login", json={"email": "alice@example.com", "password": "WrongHorse1"}),
    ):
        assert isinstance(response.json()["detail"], str)


def test_expired_session_gets_401_so_the_frontend_logs_out(client):
    # restoreSession and handleAnalyze treat 401 as "session expired".
    headers = {"Authorization": "Bearer expired-or-garbage"}

    assert client.get("/api/me", headers=headers).status_code == 401
    assert client.post(
        "/api/analyze", json={"conversation": CHAT, "user_name": "Jamie"}, headers=headers
    ).status_code == 401


# frontend/src/api/types.ts: the fields of ImportResult and of what it contains, and of ImportRecord.
IMPORT_RESULT = {
    "status", "reason", "file_hash", "conversation", "counts", "identical_examples", "choices",
    "detected_date_order", "date_order_ambiguous", "skipped_line_count", "warnings",
}
IMPORT_COUNTS = {"parsed", "already_imported", "changed_in_history", "safe", "skipped"}
IMPORT_CHOICE = {"action", "conversation", "date_order", "new_count", "skipped_count"}
MESSAGE_PREVIEW = {"sent_at", "sender", "content"}
IMPORT_RECORD = {
    "id", "created_at", "original_filename", "conversation", "status", "reason",
    "parsed_count", "added_count", "skipped_count", "changed_count",
}


def line(minute, sender, text=None):
    return f"10/10/2026, 00:{minute:02d} - {sender}: {text or f'message {minute}'}\n"


def test_import_question_confirmation_and_history_as_the_frontend_sends_and_reads_them(client):
    client.post("/api/register", json={"email": "jamie@example.com", "username": "jamie", "password": "CorrectHorse1"})
    token = client.post("/api/login", json={"email": "jamie@example.com", "password": "CorrectHorse1"}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    history = "".join(line(i, ("Jamie", "Taylor")[i % 2]) for i in range(29)) + line(29, "Taylor", "ok")
    newer = history + line(29, "Taylor", "ok") + line(30, "Jamie")

    def upload(text, **fields):  # importChat: "file", then "date_order" only when one was chosen
        return client.post(
            "/api/conversations/import",
            files={"file": ("WhatsApp Chat with Taylor.txt", text.encode(), "text/plain")},
            data=fields,
            headers=headers,
        )

    assert upload(history, date_order="day_first").status_code == 201
    asked = upload(newer, date_order="day_first").json()
    assert set(asked) == IMPORT_RESULT and set(asked["counts"]) == IMPORT_COUNTS
    assert [set(choice) for choice in asked["choices"]] == [IMPORT_CHOICE] * 3
    assert [set(example) for example in asked["identical_examples"]] == [MESSAGE_PREVIEW]
    assert asked["file_hash"] == fingerprint(newer)

    # confirmationFor + importChat: the confirmation fields, with the same date_order as the question.
    append = asked["choices"][0]
    confirmed = upload(
        newer, date_order="day_first", action=append["action"], expected_file_hash=asked["file_hash"],
        expected_reason=asked["reason"], conversation_id=str(append["conversation"]["id"]),
        expected_new_count=str(append["new_count"]),
    )
    assert (confirmed.status_code, confirmed.json()["status"]) == (200, "appended")
    assert set(confirmed.json()) == IMPORT_RESULT

    # uploadChat: a 409 for a confirmation is "stale"; its detail is a string, like every error.
    stale = upload(newer, date_order="day_first", action="create_new", expected_file_hash=asked["file_hash"],
                   expected_reason=asked["reason"])
    assert stale.status_code == 409 and isinstance(stale.json()["detail"], str)

    # getImportHistory: /api/imports?offset=0&limit=50
    page = client.get("/api/imports", params={"offset": 0, "limit": 50}, headers=headers).json()
    assert set(page) == {"items", "total", "offset", "limit"}
    assert [set(item) for item in page["items"]] == [IMPORT_RECORD] * page["total"]
    assert [item["status"] for item in page["items"]] == ["rejected", "appended", "needs_confirmation", "created"]
