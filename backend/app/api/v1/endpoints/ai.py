import logging
import json
from datetime import UTC, datetime
from uuid import UUID

import numpy as np
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.dependencies import get_current_user, get_db, get_user_from_access_token
from backend.app.models import AIConversation, AIMessage, AIPendingAction, AIUserMemory, Group, Membership, User
from backend.app.services.ai import build_graph, check_ollama, execute_pending, transcribe_audio, transcribe_pcm_audio, transcribe_pcm_window
from backend.app.services.observability import observe
from backend.app.guardrails.validation import validate_message

router = APIRouter(prefix="/ai", tags=["AI assistant"])
log = logging.getLogger(__name__)
VOICE_WS_SUBPROTOCOL = "splitmate.ai.voice.v1"
VOICE_MAX_SECONDS = 120
VOICE_HOP_SECONDS = 1.6
VOICE_OVERLAP_SECONDS = 0.8


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: UUID | None = None

    @field_validator("message")
    @classmethod
    def validate_text(cls, value: str) -> str:
        return validate_message(value)


class MemoryPatch(BaseModel):
    # Require callers to explicitly set an ID or null; an empty PATCH must not
    # silently erase the user's preference.
    preferred_group_id: UUID | None


def _message_for_history(row: AIMessage) -> dict[str, str]:
    """Pass concise conversational text to the model, not stored response JSON."""
    if row.role != "assistant":
        return {"role": row.role, "content": row.content}
    try:
        payload = json.loads(row.content)
    except (TypeError, json.JSONDecodeError):
        payload = None
    if isinstance(payload, dict) and isinstance(payload.get("message"), str):
        return {"role": "assistant", "content": payload["message"]}
    return {"role": "assistant", "content": row.content}


@router.post("/voice/transcribe")
async def voice_transcribe(file: UploadFile = File(...), _user: User = Depends(get_current_user)):
    allowed = {"audio/wav", "audio/x-wav", "audio/mpeg", "audio/mp4", "audio/webm", "audio/ogg", "audio/aac", "audio/flac"}
    if (file.content_type or "").split(";", 1)[0].strip().lower() not in allowed:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Upload a WAV, MP3, MP4, WebM, OGG, AAC, or FLAC recording.")
    audio = await file.read(25 * 1024 * 1024 + 1)
    if not audio:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "The audio recording is empty.")
    if len(audio) > 25 * 1024 * 1024:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "The recording must be 25 MB or smaller.")
    try:
        result = await run_in_threadpool(transcribe_audio, audio)
        return {"data": result}
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    except Exception as exc:
        log.warning("Local voice transcription failed for user %s: %s", _user.id, type(exc).__name__)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Local transcription is unavailable. Check the Whisper model setup and try again.") from exc


@router.websocket("/voice/stream")
async def voice_transcribe_stream(websocket: WebSocket, db: Session = Depends(get_db)):
    """Stream PCM frames to local Whisper and publish interim/final transcript events."""
    requested_protocols = [item.strip() for item in websocket.headers.get("sec-websocket-protocol", "").split(",") if item.strip()]
    if len(requested_protocols) != 2 or requested_protocols[0] != VOICE_WS_SUBPROTOCOL:
        await websocket.close(code=4401)
        return
    try:
        user = get_user_from_access_token(requested_protocols[1], db)
    except HTTPException:
        await websocket.close(code=4401)
        return

    await websocket.accept(subprotocol=VOICE_WS_SUBPROTOCOL)
    try:
        setup = await websocket.receive_json()
        if setup.get("type") != "start":
            await websocket.send_json({"type": "error", "message": "Voice stream setup is invalid."})
            await websocket.close(code=4400)
            return
        try:
            sample_rate = int(setup.get("sample_rate", 0))
        except (TypeError, ValueError):
            sample_rate = 0
        if not 8_000 <= sample_rate <= 96_000:
            await websocket.send_json({"type": "error", "message": "The microphone audio format is not supported."})
            await websocket.close(code=4400)
            return

        chunks: list[np.ndarray] = []
        total_samples = 0
        processed_samples = 0
        committed_words: list[str] = []
        hop_samples = int(sample_rate * VOICE_HOP_SECONDS)
        overlap_samples = int(sample_rate * VOICE_OVERLAP_SECONDS)

        while True:
            packet = await websocket.receive()
            if packet["type"] == "websocket.disconnect":
                break
            if packet.get("bytes") is not None:
                raw = packet["bytes"]
                if not raw or len(raw) % 4:
                    await websocket.send_json({"type": "error", "message": "The microphone sent an invalid audio frame."})
                    await websocket.close(code=1003)
                    return
                chunk = np.frombuffer(raw, dtype="<f4").copy()
                if not np.isfinite(chunk).all():
                    await websocket.send_json({"type": "error", "message": "The microphone audio frame is invalid."})
                    await websocket.close(code=1003)
                    return
                chunks.append(np.clip(chunk, -1.0, 1.0))
                total_samples += len(chunk)
                if total_samples > sample_rate * VOICE_MAX_SECONDS:
                    await websocket.send_json({"type": "error", "message": "Voice messages can be up to 2 minutes long."})
                    await websocket.close(code=1009)
                    return

                if total_samples - processed_samples >= hop_samples:
                    audio = np.concatenate(chunks)
                    window_start = max(0, processed_samples - overlap_samples)
                    window = audio[window_start:]
                    words = await run_in_threadpool(transcribe_pcm_window, window, sample_rate)
                    stable_until = max(0.0, len(window) / sample_rate - VOICE_OVERLAP_SECONDS)
                    stable = [str(word["text"]) for word in words if float(word["end"]) <= stable_until]
                    pending = [str(word["text"]) for word in words if float(word["end"]) > stable_until]
                    committed_words.extend(stable)
                    await websocket.send_json({"type": "partial", "text": " ".join(committed_words + pending).strip()})
                    processed_samples = total_samples
                continue

            text = packet.get("text")
            if text is None:
                continue
            try:
                command = json.loads(text)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "message": "Voice stream command is invalid."})
                await websocket.close(code=4400)
                return
            if command.get("type") != "stop":
                await websocket.send_json({"type": "error", "message": "Voice stream command is not supported."})
                await websocket.close(code=4400)
                return
            if not chunks:
                await websocket.send_json({"type": "error", "message": "No audio was recorded. Try again."})
                await websocket.close(code=1000)
                return
            final = await run_in_threadpool(transcribe_pcm_audio, np.concatenate(chunks), sample_rate)
            await websocket.send_json({"type": "final", **final})
            await websocket.close(code=1000)
            return
    except WebSocketDisconnect:
        return
    except ValueError as exc:
        await websocket.send_json({"type": "error", "message": str(exc)})
        await websocket.close(code=1000)
    except Exception as exc:
        log.warning("Live voice transcription failed for user %s: %s", user.id, type(exc).__name__)
        try:
            await websocket.send_json({"type": "error", "message": "Local live transcription failed. Try again or use the text box."})
            await websocket.close(code=1011)
        except RuntimeError:
            pass


@router.get("/status")
def status_check(_user: User = Depends(get_current_user)):
    return {"data": check_ollama()}


@router.post("/chat")
def chat(payload: ChatRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    conversation = db.get(AIConversation, payload.conversation_id) if payload.conversation_id else None
    if payload.conversation_id and (not conversation or conversation.user_id != user.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    if not conversation:
        conversation = AIConversation(user_id=user.id, title=payload.message.strip()[:120] or "New conversation", context="{}")
        db.add(conversation); db.commit(); db.refresh(conversation)
    history_rows = db.scalars(select(AIMessage).where(AIMessage.conversation_id == conversation.id).order_by(AIMessage.created_at.desc()).limit(8)).all()
    history = [_message_for_history(row) for row in reversed(history_rows)]
    try: clarification_context = json.loads(conversation.context or "{}")
    except (TypeError, json.JSONDecodeError): clarification_context = {}
    memory = db.get(AIUserMemory, user.id)
    preferences = {"preferred_group_id": str(memory.preferred_group_id)} if memory and memory.preferred_group_id else {}
    db.add(AIMessage(conversation_id=conversation.id, role="user", content=payload.message.strip()))
    db.commit()
    try:
        with observe("splitmate.chat", metadata={"conversation_id": str(conversation.id)}):
            output = build_graph(db, history, conversation.id, clarification_context, preferences).invoke({"user_text": payload.message.strip(), "authenticated_user_id": str(user.id)})
        response = output["response"]
        db.add(AIMessage(conversation_id=conversation.id, role="assistant", content=json.dumps(response, ensure_ascii=False)))
        conversation.context = json.dumps({
            "last_intent": response.get("intent") if response.get("missing_fields") else None,
            "missing_fields": response.get("missing_fields", []),
            "last_arguments": output.get("parsed") if response.get("missing_fields") else None,
        })
        conversation.updated_at = datetime.now(UTC)
        db.commit()
        return {"data": {**response, "conversation_id": str(conversation.id)}}
    except Exception as exc:
        db.rollback()
        db.add(AIMessage(conversation_id=conversation.id, role="assistant", content=json.dumps({"message": "Local AI is unavailable or could not understand that request."})))
        db.commit()
        log.warning("AI request failed for user %s: %s", user.id, type(exc).__name__)
        message = "The local AI model is unreachable from the API. Check OLLAMA_BASE_URL and confirm Ollama is listening on the configured host and port." if type(exc).__name__ in {"ConnectError", "ConnectTimeout"} else "Local AI could not complete that request. Please try again shortly."
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, message) from exc


@router.get("/memory", summary="Get explicit AI assistant preferences")
def get_memory(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    memory = db.get(AIUserMemory, user.id)
    group = db.get(Group, memory.preferred_group_id) if memory and memory.preferred_group_id else None
    if group:
        active = db.scalar(select(Membership.id).where(
            Membership.group_id == group.id, Membership.user_id == user.id,
            Membership.status == "active", Group.status == "active",
        ).join(Group, Group.id == Membership.group_id))
        if not active:
            group = None
    return {"data": {"preferred_group": {"id": str(group.id), "name": group.name} if group else None}}


@router.patch("/memory", summary="Save or clear an explicit AI assistant preference")
def update_memory(payload: MemoryPatch, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if payload.preferred_group_id:
        group = db.scalar(
            select(Group).join(Membership, Membership.group_id == Group.id).where(
                Group.id == payload.preferred_group_id,
                Group.status == "active",
                Membership.user_id == user.id,
                Membership.status == "active",
            )
        )
        if not group:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "An active group you belong to is required.")
    memory = db.get(AIUserMemory, user.id)
    if memory is None:
        memory = AIUserMemory(user_id=user.id)
        db.add(memory)
    memory.preferred_group_id = payload.preferred_group_id
    db.commit()
    return get_memory(db, user)


@router.delete("/memory", summary="Clear saved AI assistant preferences")
def clear_memory(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    memory = db.get(AIUserMemory, user.id)
    if memory:
        db.delete(memory)
        db.commit()
    return {"data": {"preferred_group": None}}


@router.get("/conversations")
def list_conversations(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.scalars(select(AIConversation).where(AIConversation.user_id == user.id).order_by(AIConversation.updated_at.desc()).limit(50)).all()
    return {"data": [{"id": str(item.id), "title": item.title, "updated_at": item.updated_at.isoformat()} for item in rows]}


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    conversation = db.scalar(select(AIConversation).where(AIConversation.id == conversation_id, AIConversation.user_id == user.id))
    if not conversation: raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    messages = db.scalars(select(AIMessage).where(AIMessage.conversation_id == conversation.id).order_by(AIMessage.created_at)).all()
    actions = db.scalars(select(AIPendingAction).where(AIPendingAction.conversation_id == conversation.id, AIPendingAction.user_id == user.id)).all()
    return {"data": {"id": str(conversation.id), "title": conversation.title,
        "messages": [{"role": m.role, "content": m.content, "created_at": m.created_at.isoformat()} for m in messages],
        "actions": [{"id": str(action.id), "status": action.status} for action in actions]}}


@router.post("/actions/{action_id}/confirm")
def confirm(action_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        result = execute_pending(db, action_id=action_id, user_id=user.id)
        action = db.get(AIPendingAction, action_id)
        if action and action.conversation_id:
            db.add(AIMessage(conversation_id=action.conversation_id, role="assistant", content=json.dumps({"message": "Confirmed action result.", "execution_result": result})))
            db.commit()
        return {"data": result}
    except ValueError as exc:
        if str(exc) == "Pending action not found.":
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Pending action not found.") from exc
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except Exception as exc:
        db.rollback()
        log.exception("AI action confirmation failed for user %s", user.id)
        raise HTTPException(status.HTTP_409_CONFLICT, "The action could not be completed. Review the details and try again.") from exc


@router.post("/actions/{action_id}/cancel")
def cancel(action_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    action = db.scalar(select(AIPendingAction).where(AIPendingAction.id == action_id, AIPendingAction.user_id == user.id))
    if not action: raise HTTPException(status.HTTP_404_NOT_FOUND, "Pending action not found.")
    if action.status == "pending":
        action.status = "cancelled"
        if action.conversation_id:
            db.add(AIMessage(conversation_id=action.conversation_id, role="assistant", content=json.dumps({"message": "The pending action was cancelled."})))
        db.commit()
    return {"data": {"status": action.status}}
