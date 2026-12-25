"""Shared persistence for assistant action previews awaiting confirmation."""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from backend.app.models import AIPendingAction


def create_pending_action(db: Session, *, user_id: UUID, action_type: str, payload: dict,
                          preview: dict, conversation_id: UUID | None) -> AIPendingAction:
    action = AIPendingAction(user_id=user_id, action_type=action_type, payload=json.dumps(payload),
        conversation_id=conversation_id, preview=json.dumps(preview), idempotency_key=str(uuid4()),
        status="pending", expires_at=datetime.now(UTC) + timedelta(minutes=10))
    db.add(action)
    db.commit()
    db.refresh(action)
    return action
