"""Intent routing for the conversational LangGraph workflow."""

INTENT_AGENT = {
    "CREATE_GROUP": "group_member",
    "CREATE_EXPENSE": "expense", "UPDATE_EXPENSE": "expense", "DELETE_EXPENSE": "expense",
    "GET_PERSONAL_BALANCE": "balance", "GET_GROUP_BALANCE": "balance",
    "GET_EXPENSE_HISTORY": "insights", "CREATE_SETTLEMENT": "settlement",
    "GENERAL_QUESTION": "knowledge", "GREETING": "social", "SMALL_TALK": "social",
    "OUT_OF_SCOPE": "boundary", "CLARIFICATION_REQUIRED": "supervisor",
    "UNSUPPORTED_ACTION": "supervisor",
}

# Voice transcription runs in the voice endpoints before a chat request reaches
# the graph. Only agents assigned a conversational intent need graph nodes.
GRAPH_AGENTS = frozenset(INTENT_AGENT.values())
SPECIALIST_NODES = {f"{name}_specialist": f"{name}_specialist" for name in GRAPH_AGENTS}


def route_to_specialist(state: dict) -> str:
    return f"{state['assigned_agent']}_specialist"
