"""Reusable validation of AI message and response contracts."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AssistantResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    message: str = Field(min_length=1)
    confirmation_required: bool = False
    pending_action_id: UUID | None = None
    action_preview: dict | None = None

    @model_validator(mode="after")
    def validate_confirmation(self) -> "AssistantResponse":
        if self.confirmation_required and (not self.pending_action_id or not self.action_preview):
            raise ValueError("Confirmation requires a pending action and preview.")
        return self


def validate_message(message: str) -> str:
    if not isinstance(message, str) or not message.strip():
        raise ValueError("Message must contain text.")
    if len(message) > 4000:
        raise ValueError("Message must be at most 4000 characters.")
    return message.strip()


def validate_response(response: dict) -> None:
    """Validate the response without changing its existing API representation."""
    AssistantResponse.model_validate(response)
