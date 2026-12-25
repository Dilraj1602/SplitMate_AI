"""Streamable HTTP MCP capabilities for public SplitMate operations."""

from decimal import Decimal, InvalidOperation

from mcp.server.fastmcp import FastMCP

from backend.app.services.ai import _help_chunks, _tokens

mcp = FastMCP("SplitMate", streamable_http_path="/", stateless_http=True, json_response=True)


@mcp.tool()
def calculate_equal_split(total: str, participants: int) -> list[str]:
    """Calculate equal shares to two decimal places, assigning remaining cents in order."""
    if not 1 <= participants <= 100:
        raise ValueError("Participants must be between 1 and 100.")
    try:
        amount = Decimal(total)
    except InvalidOperation as exc:
        raise ValueError("Total must be a decimal amount.") from exc
    if not amount.is_finite() or amount <= 0 or amount > Decimal("9999999999.99") or amount.as_tuple().exponent < -2:
        raise ValueError("Total must be positive with at most two decimal places.")
    base, remainder = divmod(int(amount * 100), participants)
    return [f"{Decimal(base + (index < remainder)) / 100:.2f}" for index in range(participants)]


@mcp.tool()
def search_help(query: str) -> list[str]:
    """Find relevant excerpts from the public SplitMate README."""
    if len(query) > 500:
        raise ValueError("Query must be at most 500 characters.")
    terms = set(_tokens(query))
    ranked = [(len(terms.intersection(_tokens(chunk))), chunk) for source, chunk in _help_chunks() if source == "README.md"]
    return [chunk for score, chunk in sorted(ranked, key=lambda row: row[0], reverse=True)[:5] if score]


@mcp.resource("splitmate://help/readme")
def read_help() -> str:
    """Read the public SplitMate README excerpts."""
    return "\n\n".join(chunk for source, chunk in _help_chunks() if source == "README.md")


@mcp.prompt()
def explain_expense_split(description: str) -> str:
    """Provide a reusable prompt for explaining an expense split."""
    return f"Explain the expense split described below. Identify any missing amounts or participants.\n\n{description}"


mcp_app = mcp.streamable_http_app()
