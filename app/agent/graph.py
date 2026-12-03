import logging
from langgraph.graph import END, START, StateGraph

from app.agent.nodes import (
    act_node,
    perceive_node,
    plan_node,
    reflect_node,
    sandbox_node,
)
from app.agent.state import AgentState

logger = logging.getLogger("contract_healer.agent.graph")


def should_continue(state: AgentState) -> str:
    """Conditional edge router: loop back to plan if retrying, or exit on success/failure."""
    status = state.get("status")
    if status == "retrying":
        logger.info(
            "Self-correction loop triggered: routing back to 'plan' (Attempt %d)",
            state.get("retry_count", 0) + 1,
        )
        return "plan"
    return END


def build_schema_healer_graph() -> StateGraph:
    """Construct and compile the LangGraph schema healing agent graph."""
    workflow = StateGraph(AgentState)

    # 1. Register nodes
    workflow.add_node("perceive", perceive_node)
    workflow.add_node("plan", plan_node)
    workflow.add_node("act", act_node)
    workflow.add_node("sandbox", sandbox_node)
    workflow.add_node("reflect", reflect_node)

    # 2. Add edges
    workflow.add_edge(START, "perceive")
    workflow.add_edge("perceive", "plan")
    workflow.add_edge("plan", "act")
    workflow.add_edge("act", "sandbox")
    workflow.add_edge("sandbox", "reflect")

    # 3. Add conditional edge from reflect
    workflow.add_conditional_edges(
        "reflect",
        should_continue,
        {
            "plan": "plan",
            END: END,
        },
    )

    return workflow.compile()


# Pre-compiled agent graph
healing_graph = build_schema_healer_graph()
