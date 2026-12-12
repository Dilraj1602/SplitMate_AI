from collections.abc import Generator
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.db.session import Base
from backend.app.dependencies import get_db
from backend.app.main import app
from backend.app.models import Group, Membership, User
from backend.app.services.auth import make_access_token
from backend.app.services.ai import (
    GroupArguments,
    IntentClassification,
    _answer_knowledge_question,
    build_graph,
)


def _engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return engine


def test_greeting_does_not_need_a_running_llm(monkeypatch):
    engine = _engine()
    try:
        with Session(engine) as db:
            user = User(username="hello", display_name="Hello", email="hello@test.invalid", is_active=True, is_email_verified=True)
            db.add(user)
            db.commit()
            monkeypatch.setattr("backend.app.services.ai._model", lambda: (_ for _ in ()).throw(AssertionError("model should not be called")))
            result = build_graph(db).invoke({"user_text": "hii", "authenticated_user_id": str(user.id)})["response"]
            assert result["intent"] == "GREETING"
            assert result["message"] == "Hi! How are you?"
            assert "expense" not in result["message"].casefold()
    finally:
        engine.dispose()


def test_ai_can_create_group_through_existing_group_logic(monkeypatch):
    engine = _engine()
    secret = "test-secret-key-that-is-at-least-32-bytes-long"
    monkeypatch.setattr("backend.app.config.settings.secret_key", secret)
    monkeypatch.setattr("backend.app.api.v1.endpoints.product.settings.secret_key", secret)
    try:
        with Session(engine) as db:
            user = User(username="owner", display_name="Owner", email="owner@test.invalid", is_active=True, is_email_verified=True)
            db.add(user)
            db.commit()

            class FakeStructuredModel:
                schema = None
                def with_structured_output(self, schema):
                    self.schema = schema
                    return self
                def with_retry(self, **_kwargs):
                    return self
                def invoke(self, _messages):
                    if self.schema is IntentClassification:
                        return IntentClassification(intent="CREATE_GROUP")
                    return GroupArguments(name="Testing")

            monkeypatch.setattr("backend.app.services.ai._model", FakeStructuredModel)
            result = build_graph(db).invoke({"user_text": "Hi, create a group with name Testing", "authenticated_user_id": str(user.id)})["response"]
            assert result["intent"] == "CREATE_GROUP"
            assert result["data"]["name"] == "Testing"
            group = db.scalar(select(Group).where(Group.name == "Testing"))
            membership = db.scalar(select(Membership).where(Membership.group_id == group.id, Membership.user_id == user.id))
            assert membership.role == "admin" and membership.status == "active"
    finally:
        engine.dispose()


def test_out_of_scope_request_is_declined_without_help_retrieval_or_mutation(monkeypatch):
    engine = _engine()
    try:
        with Session(engine) as db:
            user = User(username="scope", display_name="Scope", email="scope@test.invalid", is_active=True, is_email_verified=True)
            db.add(user)
            db.commit()

            monkeypatch.setattr("backend.app.services.ai._model", lambda: (_ for _ in ()).throw(AssertionError("unrelated questions should not call the model")))
            monkeypatch.setattr("backend.app.services.ai._answer_knowledge_question", lambda *_args: (_ for _ in ()).throw(AssertionError("RAG must not answer unrelated queries")))
            result = build_graph(db).invoke({"user_text": "Who is the PM of India?", "authenticated_user_id": str(user.id)})["response"]

            assert result["intent"] == "OUT_OF_SCOPE"
            assert "can’t help with that topic" in result["message"]
            assert db.scalars(select(Group)).all() == []
    finally:
        engine.dispose()


def test_ai_memory_api_is_explicit_and_scoped_to_membership(monkeypatch):
    engine = _engine()
    secret = "test-secret-key-that-is-at-least-32-bytes-long"
    monkeypatch.setattr("backend.app.dependencies.settings.secret_key", secret)
    monkeypatch.setattr("backend.app.services.auth.settings.secret_key", secret)

    def override_db() -> Generator[Session, None, None]:
        with Session(engine, autoflush=False) as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    try:
        with Session(engine) as db:
            user = User(username="memory", display_name="Memory", email="memory@test.invalid", is_active=True, is_email_verified=True)
            outsider = User(username="outsider", display_name="Outsider", email="outsider@test.invalid", is_active=True, is_email_verified=True)
            db.add_all([user, outsider])
            db.flush()
            group = Group(name="Testing", normalized_name="testing", currency="INR", status="active", created_by_user_id=user.id)
            db.add(group)
            db.flush()
            db.add(Membership(group_id=group.id, user_id=user.id, role="admin", status="active"))
            db.commit()
            group_id = group.id
            headers = {"Authorization": f"Bearer {make_access_token(user)}"}
            outsider_headers = {"Authorization": f"Bearer {make_access_token(outsider)}"}

        client = TestClient(app)
        assert client.get("/api/v1/ai/memory").status_code == 401
        assert client.patch("/api/v1/ai/memory", json={}, headers=headers).status_code == 422
        assert client.patch("/api/v1/ai/memory", json={"preferred_group_id": str(group_id)}, headers=outsider_headers).status_code == 404
        saved = client.patch("/api/v1/ai/memory", json={"preferred_group_id": str(group_id)}, headers=headers)
        assert saved.status_code == 200 and saved.json()["data"]["preferred_group"]["name"] == "Testing"
        cleared = client.patch("/api/v1/ai/memory", json={"preferred_group_id": None}, headers=headers)
        assert cleared.status_code == 200 and cleared.json()["data"]["preferred_group"] is None
        saved = client.patch("/api/v1/ai/memory", json={"preferred_group_id": str(group_id)}, headers=headers)
        assert saved.status_code == 200
        assert client.delete("/api/v1/ai/memory", headers=headers).json()["data"]["preferred_group"] is None
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def test_rag_uses_retrieved_documents_and_rejects_unknown_citations(monkeypatch):
    monkeypatch.setattr("backend.app.services.ai._help_chunks", lambda: (("AI_HELP.md", "Group creation lets a user create a group."), ("README.md", "Use Docker Compose to run the application.")))

    class Answer:
        content = "Groups are created by the signed-in user [AI_HELP.md]. [untrusted.md]"

    class FakeModel:
        def invoke(self, _messages):
            return Answer()

    monkeypatch.setattr("backend.app.services.ai._model", FakeModel)
    result = _answer_knowledge_question("How can I create a group?", "GENERAL_QUESTION")
    assert result["sources"] == ["AI_HELP.md"]
    assert "[AI_HELP.md]" in result["message"]
    assert "untrusted.md" not in result["message"]
