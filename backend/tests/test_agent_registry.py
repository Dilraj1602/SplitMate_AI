from copy import deepcopy

import pytest

from backend.app.agents.registry import (
    AGENT_PERSONAS,
    APPROVED_AGENT_TOOLS,
    PERSONAS_PATH,
    load_personas,
    validate_persona_registry,
)
from backend.app.services.ai import INTENT_AGENT


def test_persona_yaml_loads_all_agents_and_code_routes_to_registered_personas():
    personas = load_personas()

    assert personas == AGENT_PERSONAS
    assert all(agent in personas for agent in INTENT_AGENT.values())
    assert {agent: set(persona["tools"]) for agent, persona in personas.items()} == {
        agent: set(persona["tools"]) for agent, persona in AGENT_PERSONAS.items()
    }
    assert PERSONAS_PATH.name == "personas.yaml"


def test_persona_yaml_tool_names_cannot_expand_code_capabilities():
    import yaml

    with PERSONAS_PATH.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file)
    config = deepcopy(config)
    config["agents"]["social"]["tools"].append("delete_account")

    with pytest.raises(ValueError, match="unapproved tools"):
        validate_persona_registry(config)


def test_persona_yaml_must_define_exactly_the_code_registered_agents():
    import yaml

    with PERSONAS_PATH.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file)
    config = deepcopy(config)
    del config["agents"]["boundary"]

    with pytest.raises(ValueError, match="missing=.*boundary"):
        validate_persona_registry(config)


def test_yaml_tool_allowlists_are_nonempty_and_owned_by_python():
    assert set(APPROVED_AGENT_TOOLS) == set(AGENT_PERSONAS)
    for agent, persona in AGENT_PERSONAS.items():
        assert persona["tools"]
        assert set(persona["tools"]) <= APPROVED_AGENT_TOOLS[agent]
