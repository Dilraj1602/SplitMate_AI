from collections.abc import Generator

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

from backend.app.api.v1.endpoints.ai import VOICE_WS_SUBPROTOCOL
from backend.app.db.session import Base
from backend.app.dependencies import get_db
from backend.app.main import app
from backend.app.models import User
from backend.app.services.auth import make_access_token


def test_voice_websocket_streams_interim_and_final_local_transcripts(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    secret = "voice-stream-test-secret-at-least-32-bytes"
    monkeypatch.setattr("backend.app.dependencies.settings.secret_key", secret)
    monkeypatch.setattr("backend.app.services.auth.settings.secret_key", secret)

    def override_db() -> Generator[Session, None, None]:
        with Session(engine, autoflush=False) as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr("backend.app.api.v1.endpoints.ai.transcribe_pcm_window", lambda samples, sample_rate: [{"text": "hello", "start": 0.1, "end": 0.5}])
    monkeypatch.setattr("backend.app.api.v1.endpoints.ai.transcribe_pcm_audio", lambda samples, sample_rate: {"transcript": "Hello there.", "language": "en", "duration_seconds": 2.0})
    try:
        with Session(engine) as db:
            user = User(username="voice", display_name="Voice", email="voice@test.invalid", is_active=True, is_email_verified=True)
            db.add(user)
            db.commit()
            token = make_access_token(user)

        client = TestClient(app)
        with client.websocket_connect("/api/v1/ai/voice/stream", subprotocols=[VOICE_WS_SUBPROTOCOL, token]) as websocket:
            assert websocket.accepted_subprotocol == VOICE_WS_SUBPROTOCOL
            websocket.send_json({"type": "start", "sample_rate": 16_000})
            websocket.send_bytes(np.zeros(26_000, dtype="<f4").tobytes())
            assert websocket.receive_json() == {"type": "partial", "text": "hello"}
            websocket.send_json({"type": "stop"})
            final = websocket.receive_json()
            assert final["type"] == "final"
            assert final["transcript"] == "Hello there."
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def test_voice_websocket_requires_the_voice_protocol_and_access_token():
    client = TestClient(app)
    with pytest.raises(WebSocketDisconnect) as disconnected:
        with client.websocket_connect("/api/v1/ai/voice/stream", subprotocols=[VOICE_WS_SUBPROTOCOL]):
            pass
    assert disconnected.value.code == 4401
