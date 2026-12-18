"""The LangGraph workflow.

    START -> lookup -> plan -> guard -> approval -> execute -> END
                                           |  (rejected) --------> END

State is checkpointed after every node, so a run survives a restart:
- `approval` calls interrupt(); the run stays parked until a reviewer decides.
- `plan` retries, then falls back to the rule planner if the model keeps failing.
- `execute` retries transient gateway errors. If they persist, the run stops
  and can be resumed later from the same checkpoint without planning again.
"""
from typing import Callable, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, RetryPolicy, interrupt

from app.planner import ORDER_ID, Planner, Proposal, RulePlanner
from app.store import POLICY, Ledger, find_order


class GatewayError(Exception):
    """A transient failure while carrying out an action."""


class State(TypedDict, total=False):
    run_id: str
    ticket: str
    order: dict | None
    proposal: dict
    planned_by: str
    warnings: list[str]
    decision: dict
    outcome: str


def guard_proposal(proposal: dict, order: dict | None) -> tuple[dict, list[str]]:
    """Limits the model cannot talk its way past."""
    proposal, warnings = dict(proposal), []
    if proposal["action"] != "refund":
        proposal["amount"] = 0.0
        return proposal, warnings
    problem = None
    if order is None:
        problem = "no order to refund"
    elif order["status"] != "delivered":
        problem = "order is not delivered"
    elif order["days_since_delivery"] > POLICY["return_window_days"]:
        problem = "outside the return window"
    elif proposal["amount"] > order["total"]:
        problem = "refund exceeds the order total"
    elif proposal["amount"] > POLICY["escalate_refund_above"]:
        problem = "refund above the limit"
    if problem:
        warnings.append(f"refund blocked: {problem}")
        proposal.update(action="escalate", amount=0.0, message="A specialist will review your request.",
                        reason=problem)
    return proposal, warnings


def build_graph(planner: Planner, ledger: Ledger, checkpointer,
                gateway: Callable[[str, dict], None] = lambda run_id, action: None,
                retry_wait: float = 0.5):
    def lookup(state: State):
        match = ORDER_ID.search(state["ticket"])
        return {"order": find_order(match.group(0) if match else None)}

    def plan(state: State):
        warnings = []
        error: Exception | None = None
        for _ in range(2):
            try:
                proposal = planner.propose(state["ticket"], state["order"], POLICY)
                return {"proposal": proposal.model_dump(), "planned_by": planner.name, "warnings": warnings}
            except Exception as caught:  # network, HTTP or invalid JSON from the model
                error = caught
        fallback = RulePlanner()
        warnings.append(f"model unavailable ({type(error).__name__}); used rule planner")
        proposal = fallback.propose(state["ticket"], state["order"], POLICY)
        return {"proposal": proposal.model_dump(), "planned_by": fallback.name, "warnings": warnings}

    def guard(state: State):
        proposal, warnings = guard_proposal(state["proposal"], state["order"])
        return {"proposal": proposal, "warnings": state.get("warnings", []) + warnings}

    def approval(state: State) -> Command[Literal["execute", "__end__"]]:
        # Nothing with side effects may run before interrupt(): this node re-runs on resume.
        decision = interrupt({"proposal": state["proposal"], "order": state["order"],
                              "warnings": state.get("warnings", [])})
        if not decision.get("approve"):
            return Command(goto=END, update={"decision": decision, "outcome": "rejected"})
        proposal = dict(state["proposal"])
        for field in ("message", "amount"):
            if decision.get(field) is not None:
                proposal[field] = decision[field]
        # A reviewer's edit is held to the same limits as the model's proposal.
        proposal, warnings = guard_proposal(Proposal(**proposal).model_dump(), state["order"])
        if warnings:
            return Command(goto=END, update={"decision": decision, "outcome": "blocked",
                                             "proposal": proposal,
                                             "warnings": state.get("warnings", []) + warnings})
        return Command(goto="execute", update={"decision": decision, "proposal": proposal})

    def execute(state: State):
        gateway(state["run_id"], state["proposal"])
        applied = ledger.apply(state["run_id"], state["proposal"])
        return {"outcome": "executed" if applied else "already_executed"}

    builder = StateGraph(State)
    builder.add_node("lookup", lookup)
    builder.add_node("plan", plan)
    builder.add_node("guard", guard)
    builder.add_node("approval", approval)
    builder.add_node("execute", execute, retry_policy=RetryPolicy(
        max_attempts=3, initial_interval=retry_wait, retry_on=GatewayError))
    builder.add_edge(START, "lookup")
    builder.add_edge("lookup", "plan")
    builder.add_edge("plan", "guard")
    builder.add_edge("guard", "approval")
    builder.add_edge("execute", END)
    return builder.compile(checkpointer=checkpointer)
