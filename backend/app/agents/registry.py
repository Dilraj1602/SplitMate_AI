"""Load and validate the static, non-executable agent persona registry."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


PERSONAS_PATH = Path(__file__).with_name("personas.yaml")

# This is the code-owned capability boundary. YAML may name these tools, but it
# cannot add an implementation or grant a capability absent from this map.
APPROVED_AGENT_TOOLS: dict[str, frozenset[str]] = {
    "supervisor": frozenset({"route_specialist", "validate_agent_result"}),
    "social": frozenset({"respond_socially"}),
    "boundary": frozenset({"decline_out_of_scope"}),
    "group_member": frozenset({"create_group", "resolve_authorized_group", "resolve_group_members"}),
    "expense": frozenset({"prepare_expense_preview"}),
    "balance": frozenset({"get_personal_balances", "get_group_balances"}),
    "settlement": frozenset({"prepare_settlement_preview"}),
    "insights": frozenset({"get_expense_history"}),
    "knowledge": frozenset({"retrieve_help_documents"}),
    "voice": frozenset({"transcribe_audio"}),
}


class AgentPersona(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    identity: str = Field(min_length=1)
    expertise: str = Field(min_length=1)
    responsibility: str = Field(min_length=1)
    instructions: str = Field(min_length=1)
    tools: tuple[str, ...] = Field(min_length=1)
    input: str = Field(min_length=1)
    output: str = Field(min_length=1)
    limitations: str = Field(min_length=1)
    escalation: str = Field(min_length=1)
    errors: str = Field(min_length=1)
    responses: dict[str, str] = Field(default_factory=dict)


class PersonaRegistryFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1]
    agents: dict[str, AgentPersona]


def validate_persona_registry(data: object) -> dict[str, dict]:
    """Validate persona structure, registered agents, and safe tool identifiers."""
    config = PersonaRegistryFile.model_validate(data)
    configured_agents = set(config.agents)
    approved_agents = set(APPROVED_AGENT_TOOLS)
    if configured_agents != approved_agents:
        missing = sorted(approved_agents - configured_agents)
        unknown = sorted(configured_agents - approved_agents)
        raise ValueError(f"Persona agent IDs do not match the Python registry (missing={missing}, unknown={unknown}).")

    for agent_id, persona in config.agents.items():
        if len(persona.tools) != len(set(persona.tools)):
            raise ValueError(f"Persona '{agent_id}' contains duplicate tool identifiers.")
        unapproved_tools = set(persona.tools) - APPROVED_AGENT_TOOLS[agent_id]
        if unapproved_tools:
            raise ValueError(f"Persona '{agent_id}' references unapproved tools: {sorted(unapproved_tools)}.")
        if any(not response.strip() for response in persona.responses.values()):
            raise ValueError(f"Persona '{agent_id}' contains an empty response template.")

    return {agent_id: persona.model_dump(mode="python") for agent_id, persona in config.agents.items()}


def load_personas(path: Path = PERSONAS_PATH) -> dict[str, dict]:
    """Load persona YAML safely and fail startup on invalid/missing configuration."""
    try:
        with path.open("r", encoding="utf-8") as file:
            data = yaml.safe_load(file)
        return validate_persona_registry(data)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        raise RuntimeError(f"Could not load agent personas from {path}: {exc}") from exc


AGENT_PERSONAS = load_personas()
