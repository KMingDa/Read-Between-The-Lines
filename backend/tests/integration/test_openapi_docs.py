"""OpenAPI documentation of the conversation endpoints matches what they really return."""

import pytest

from app.domain.imports import fingerprint
from app.main import app

ERROR = {"$ref": "#/components/schemas/ErrorResponse"}
VALIDATION_ERROR = {"$ref": "#/components/schemas/HTTPValidationError"}
CONVERSATION = "/api/conversations/{conversation_id}"
PROFILE = CONVERSATION + "/profile"
PARTICIPANT = CONVERSATION + "/participants/{participant_id}"
FACT = CONVERSATION + "/profile-facts/{fact_id}"

# 422 on detail, messages and delete is FastAPI's own validation of the path and query
# parameters (e.g. a non-integer conversation_id); it was already documented before.
DOCUMENTED = {
    ("post", "/api/conversations/import"): {
        "200": None, "201": None, "401": ERROR, "404": ERROR, "409": ERROR, "413": ERROR, "422": "either",
    },
    ("get", "/api/imports"): {"200": None, "401": ERROR, "422": VALIDATION_ERROR},
    ("get", "/api/conversations"): {"200": None, "401": ERROR},
    ("get", CONVERSATION): {"200": None, "401": ERROR, "404": ERROR, "422": VALIDATION_ERROR},
    ("get", CONVERSATION + "/messages"): {"200": None, "401": ERROR, "404": ERROR, "422": VALIDATION_ERROR},
    ("delete", CONVERSATION): {"204": None, "401": ERROR, "404": ERROR, "422": VALIDATION_ERROR},
    # profiles
    ("patch", PARTICIPANT): {"200": None, "401": ERROR, "404": ERROR, "409": ERROR, "422": VALIDATION_ERROR},
    ("get", PROFILE): {"200": None, "401": ERROR, "404": ERROR, "422": VALIDATION_ERROR},
    ("get", PARTICIPANT + "/profile"): {"200": None, "401": ERROR, "404": ERROR, "422": VALIDATION_ERROR},
    ("post", PROFILE + "/facts"): {"201": None, "401": ERROR, "404": ERROR, "422": VALIDATION_ERROR},
    ("post", PARTICIPANT + "/profile/facts"): {"201": None, "401": ERROR, "404": ERROR, "422": VALIDATION_ERROR},
    ("patch", FACT): {"200": None, "401": ERROR, "404": ERROR, "409": ERROR, "422": "either"},
    ("delete", FACT): {"204": None, "401": ERROR, "404": ERROR, "409": ERROR, "422": "either"},
    ("get", FACT + "/history"): {"200": None, "401": ERROR, "404": ERROR, "422": VALIDATION_ERROR},
    ("post", PROFILE + "/measured-facts/refresh"): {"200": None, "401": ERROR, "404": ERROR, "422": VALIDATION_ERROR},
}


def operation(method, path):
    return app.openapi()["paths"][path][method]


def schema_of(response):
    return response["content"]["application/json"]["schema"]


def example_of(method, path, status):
    return operation(method, path)["responses"][status]["content"]["application/json"]["example"]


@pytest.mark.parametrize("method, path", sorted(DOCUMENTED))
def test_operation_documents_exactly_its_status_codes(method, path):
    assert set(operation(method, path)["responses"]) == set(DOCUMENTED[(method, path)])


@pytest.mark.parametrize("method, path", sorted(DOCUMENTED))
def test_error_responses_document_the_detail_body(method, path):
    responses = operation(method, path)["responses"]
    for status, expected in DOCUMENTED[(method, path)].items():
        if expected == "either":
            assert schema_of(responses[status]) == {"anyOf": [ERROR, VALIDATION_ERROR]}
        elif expected is not None:
            assert schema_of(responses[status]) == expected
    assert responses["401"]["headers"]["WWW-Authenticate"]["schema"] == {"type": "string"}


def test_error_response_schema_is_a_required_string_detail():
    schemas = app.openapi()["components"]["schemas"]

    assert schemas["ErrorResponse"]["properties"] == {"detail": {"type": "string", "title": "Detail"}}
    assert schemas["ErrorResponse"]["required"] == ["detail"]
    assert "HTTPValidationError" in schemas  # the other half of the import 422 must resolve


def test_documented_examples_are_what_the_api_returns(client):
    client.post("/api/register", json={"email": "alice@example.com", "username": "alice", "password": "CorrectHorse1"})
    token = client.post("/api/login", json={"email": "alice@example.com", "password": "CorrectHorse1"}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    def upload(data, name="WhatsApp Chat with Alex.txt"):
        return client.post("/api/conversations/import", files={"file": (name, data, "text/plain")}, headers=headers)

    chat = b"10/10/2026, 21:01 - Alex: hi\n"
    assert upload(chat).status_code == 201
    other = "10/10/2026, 21:02 - Alex: hi\n"
    confirm_append_to_a_missing_conversation = client.post(
        "/api/conversations/import",
        files={"file": ("other.txt", other.encode(), "text/plain")},
        data={"action": "append", "expected_file_hash": fingerprint(other), "expected_reason": "identical_looking",
              "conversation_id": "999", "expected_new_count": "1"},
        headers=headers,
    )
    actual = {
        ("get", "/api/conversations", "401"): client.get("/api/conversations"),
        ("get", CONVERSATION, "404"): client.get("/api/conversations/999", headers=headers),
        ("get", CONVERSATION + "/messages", "404"): client.get("/api/conversations/999/messages", headers=headers),
        ("delete", CONVERSATION, "404"): client.delete("/api/conversations/999", headers=headers),
        ("post", "/api/conversations/import", "404"): confirm_append_to_a_missing_conversation,
        ("post", "/api/conversations/import", "409"): upload(chat),
        ("get", "/api/imports", "401"): client.get("/api/imports"),
        ("post", "/api/conversations/import", "413"): upload(b"x" * (5 * 1024 * 1024 + 1), "big.txt"),
        ("post", "/api/conversations/import", "422"): upload(b"", "empty.txt"),
    }

    for (method, path, status), response in actual.items():
        assert str(response.status_code) == status
        assert response.json() == example_of(method, path, status)


def test_documented_profile_examples_are_what_the_api_returns(client):
    client.post("/api/register", json={"email": "alice@example.com", "username": "alice", "password": "CorrectHorse1"})
    token = client.post("/api/login", json={"email": "alice@example.com", "password": "CorrectHorse1"}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    chat = "".join(f"1{d}/10/2026, 09:0{i} - {('Alex', 'Sam')[i % 2]}: hi\n" for d in range(3, 9) for i in range(2))
    cid = client.post("/api/conversations/import", files={"file": ("chat.txt", chat.encode(), "text/plain")},
                      headers=headers).json()["conversation"]["id"]
    client.post(f"/api/conversations/{cid}/profile/measured-facts/refresh", headers=headers)
    alex = client.get(f"/api/conversations/{cid}", headers=headers).json()["participants"][0]["id"]
    measured = client.get(f"/api/conversations/{cid}/participants/{alex}/profile", headers=headers).json()["measured_facts"][0]
    note = {"category": "background", "setting": "general", "statement": "Lives in Lisbon"}

    def at(path, **ids):
        return path.format(conversation_id=ids.get("cid", cid), participant_id=ids.get("pid", alex), fact_id=ids.get("fid", 999))

    actual = {
        ("patch", PARTICIPANT, "404"): client.patch(at(PARTICIPANT, pid=999), json={"is_self": True}, headers=headers),
        ("get", PROFILE, "404"): client.get(at(PROFILE, cid=999), headers=headers),
        ("get", PARTICIPANT + "/profile", "404"): client.get(at(PARTICIPANT + "/profile", pid=999), headers=headers),
        ("post", PROFILE + "/facts", "404"): client.post(at(PROFILE + "/facts", cid=999), json=note, headers=headers),
        ("post", PARTICIPANT + "/profile/facts", "404"): client.post(
            at(PARTICIPANT + "/profile/facts", pid=999), json=note, headers=headers
        ),
        ("patch", FACT, "404"): client.patch(at(FACT, cid=999), json={"statement": "x"}, headers=headers),
        ("patch", FACT, "409"): client.patch(at(FACT), json={"statement": "x"}, headers=headers),
        ("patch", FACT, "422"): client.patch(at(FACT, fid=measured["id"]), json={"statement": "x"}, headers=headers),
        ("delete", FACT, "404"): client.delete(at(FACT, cid=999), headers=headers),
        ("delete", FACT, "409"): client.delete(at(FACT), headers=headers),
        ("delete", FACT, "422"): client.delete(at(FACT, fid=measured["id"]), headers=headers),
        ("get", FACT + "/history", "404"): client.get(at(FACT + "/history"), headers=headers),
        ("post", PROFILE + "/measured-facts/refresh", "404"): client.post(
            at(PROFILE + "/measured-facts/refresh", cid=999), headers=headers
        ),
    }

    for (method, path, status), response in actual.items():
        assert str(response.status_code) == status, (method, path)
        assert response.json() == example_of(method, path, status), (method, path)


def test_the_list_form_of_the_import_422_is_fastapis_validation_error(client):
    client.post("/api/register", json={"email": "alice@example.com", "username": "alice", "password": "CorrectHorse1"})
    token = client.post("/api/login", json={"email": "alice@example.com", "password": "CorrectHorse1"}).json()["access_token"]

    response = client.post("/api/conversations/import", headers={"Authorization": f"Bearer {token}"})  # no file

    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)
