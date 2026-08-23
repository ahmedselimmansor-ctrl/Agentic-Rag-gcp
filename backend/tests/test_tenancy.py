"""Cross-tenant isolation.

Before this work every one of these assertions failed: `GET /api/chats` returned
every conversation in the database and `GET /api/traces` dumped every user's
prompts and answers.
"""

from tests.conftest import auth_header


def make_chat(client, tokens, title="Private chat"):
    created = client.post("/api/chats", headers=auth_header(tokens))
    assert created.status_code == 201
    chat_id = created.json()["id"]
    client.patch(f"/api/chats/{chat_id}", headers=auth_header(tokens), json={"title": title})
    return chat_id


def test_chat_list_is_scoped_to_owner(client, alice, bob):
    make_chat(client, alice, "alice only")
    make_chat(client, bob, "bob only")

    alice_titles = {c["title"] for c in client.get("/api/chats", headers=auth_header(alice)).json()}
    bob_titles = {c["title"] for c in client.get("/api/chats", headers=auth_header(bob)).json()}

    assert alice_titles == {"alice only"}
    assert bob_titles == {"bob only"}


def test_cannot_read_another_users_chat(client, alice, bob):
    chat_id = make_chat(client, alice)
    response = client.get(f"/api/chats/{chat_id}", headers=auth_header(bob))
    # 404 rather than 403, so ids cannot be probed for existence.
    assert response.status_code == 404


def test_cannot_read_another_users_messages(client, alice, bob):
    chat_id = make_chat(client, alice)
    assert client.get(f"/api/chats/{chat_id}/messages", headers=auth_header(bob)).status_code == 404


def test_cannot_rename_another_users_chat(client, alice, bob):
    chat_id = make_chat(client, alice)
    response = client.patch(
        f"/api/chats/{chat_id}", headers=auth_header(bob), json={"title": "hijacked"}
    )
    assert response.status_code == 404
    assert client.get(f"/api/chats/{chat_id}", headers=auth_header(alice)).json()["title"] != "hijacked"


def test_cannot_delete_another_users_chat(client, alice, bob):
    chat_id = make_chat(client, alice)
    assert client.delete(f"/api/chats/{chat_id}", headers=auth_header(bob)).status_code == 404
    assert client.get(f"/api/chats/{chat_id}", headers=auth_header(alice)).status_code == 200


def test_cannot_read_another_users_memories(client, alice, bob):
    chat_id = make_chat(client, alice)
    assert client.get(f"/api/chats/{chat_id}/memories", headers=auth_header(bob)).status_code == 404


def test_traces_are_scoped_to_owner(client, alice, bob, db_session):
    from app.core.ids import new_id
    from app.models.trace import Trace

    for tokens, marker in ((alice, "alice-secret"), (bob, "bob-secret")):
        user_id = client.get("/api/auth/me", headers=auth_header(tokens)).json()["id"]
        db_session.add(
            Trace(id=new_id(), user_id=user_id, query=marker, answer=marker, latency_ms=1)
        )
    db_session.commit()

    alice_queries = {t["query"] for t in client.get("/api/traces", headers=auth_header(alice)).json()}
    bob_queries = {t["query"] for t in client.get("/api/traces", headers=auth_header(bob)).json()}

    assert alice_queries == {"alice-secret"}
    assert bob_queries == {"bob-secret"}


def test_admin_trace_endpoint_requires_admin(client, alice, bob):
    # alice registered first and is therefore the bootstrap admin.
    assert client.get("/api/traces/all", headers=auth_header(alice)).status_code == 200
    assert client.get("/api/traces/all", headers=auth_header(bob)).status_code == 403


def test_document_list_is_scoped(client, alice, bob, sample_upload):
    with sample_upload.open("rb") as handle:
        upload = client.post(
            "/api/documents",
            headers=auth_header(alice),
            files={"file": ("notes.md", handle, "text/markdown")},
        )
    assert upload.status_code == 202, upload.text
    document_id = upload.json()["id"]

    assert client.get("/api/documents", headers=auth_header(bob)).json() == []
    assert client.get(f"/api/documents/{document_id}", headers=auth_header(bob)).status_code == 404
    assert client.get(f"/api/documents/{document_id}", headers=auth_header(alice)).status_code == 200


def test_cannot_delete_another_users_document(client, alice, bob, sample_upload):
    with sample_upload.open("rb") as handle:
        document_id = client.post(
            "/api/documents",
            headers=auth_header(alice),
            files={"file": ("notes.md", handle, "text/markdown")},
        ).json()["id"]

    assert client.delete(f"/api/documents/{document_id}", headers=auth_header(bob)).status_code == 404
    assert client.get(f"/api/documents/{document_id}", headers=auth_header(alice)).status_code == 200


def test_cannot_attach_another_users_document_to_chat(client, alice, bob, sample_upload):
    """A borrowed document id must be filtered out of retrieval scope."""
    from app.api.deps import owned_document_ids
    from app.db.session import SessionLocal
    from app.models.user import User

    with sample_upload.open("rb") as handle:
        document_id = client.post(
            "/api/documents",
            headers=auth_header(alice),
            files={"file": ("notes.md", handle, "text/markdown")},
        ).json()["id"]

    bob_id = client.get("/api/auth/me", headers=auth_header(bob)).json()["id"]
    session = SessionLocal()
    try:
        assert owned_document_ids(session, [document_id], session.get(User, bob_id)) == []
    finally:
        session.close()


def test_cannot_upload_into_another_users_chat(client, alice, bob, sample_upload):
    chat_id = make_chat(client, alice)
    with sample_upload.open("rb") as handle:
        response = client.post(
            "/api/documents",
            headers=auth_header(bob),
            files={"file": ("notes.md", handle, "text/markdown")},
            data={"conversation_id": chat_id},
        )
    assert response.status_code == 404
