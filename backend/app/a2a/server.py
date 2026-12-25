"""JSON-RPC A2A endpoint for public SplitMate product help."""

import asyncio
from typing import TypedDict

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.apps import A2AStarletteApplication
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import AgentCapabilities, AgentCard, AgentSkill
from a2a.utils import new_agent_text_message, new_task
from langgraph.graph import END, StateGraph

from backend.app.config import settings
from backend.app.guardrails.validation import validate_message, validate_response
from backend.app.services.ai import _answer_knowledge_question
from backend.app.services.observability import observe


class HelpState(TypedDict, total=False):
    question: str
    response: dict


def build_help_graph():
    def answer(state: HelpState) -> HelpState:
        response = _answer_knowledge_question(state["question"], "GENERAL_QUESTION")
        validate_response(response)
        return {"response": response}

    graph = StateGraph(HelpState)
    graph.add_node("knowledge", answer)
    graph.set_entry_point("knowledge")
    graph.add_edge("knowledge", END)
    return graph.compile()


class SplitMateHelpExecutor(AgentExecutor):
    def __init__(self):
        self.graph = build_help_graph()

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        if context.message is None or not context.task_id or not context.context_id:
            raise ValueError("A message and task context are required.")
        if context.current_task is None:
            await event_queue.enqueue_event(new_task(context.message))
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        await updater.start_work()
        try:
            question = validate_message(context.get_user_input())
            with observe("a2a.help", metadata={"task_id": context.task_id}):
                result = await asyncio.to_thread(self.graph.invoke, {"question": question})
            message = new_agent_text_message(result["response"]["message"], context.context_id, context.task_id)
            await updater.complete(message)
        except Exception as exc:
            message = new_agent_text_message(type(exc).__name__ + ": unable to answer this request.",
                                             context.context_id, context.task_id)
            await updater.failed(message)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        if not context.task_id or not context.context_id:
            raise ValueError("Task context is required.")
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


def build_a2a_app():
    card = AgentCard(
        name="SplitMate Help Agent",
        description="Answers questions about SplitMate product documentation.",
        url=settings.a2a_public_url,
        version="0.1.0",
        capabilities=AgentCapabilities(streaming=True),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[AgentSkill(id="product_help", name="Product help",
                           description="Find answers in SplitMate help documents.", tags=["help"])],
    )
    handler = DefaultRequestHandler(agent_executor=SplitMateHelpExecutor(), task_store=InMemoryTaskStore())
    return A2AStarletteApplication(agent_card=card, http_handler=handler).build(rpc_url="/")
