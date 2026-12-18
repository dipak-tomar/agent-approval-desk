import json
import os

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.graph import GatewayError, build_graph, guard_proposal
from app.planner import Proposal, RulePlanner
from app.store import MemoryLedger, find_order

os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret")
os.environ.setdefault("AGENT_PASSWORD", "agent-test-password")
os.environ.setdefault("REVIEWER_PASSWORD", "reviewer-test-password")

from app.api import create_app  # noqa: E402


def make(planner=None, gateway=lambda *a: None, checkpointer=None, ledger=None):
    ledger = ledger or MemoryLedger()
    graph = build_graph(planner or RulePlanner(), ledger, checkpointer or InMemorySaver(),
                        gateway=gateway, retry_wait=0)
    return graph, ledger


def config(run_id="r1"):
    return {"configurable": {"thread_id": run_id}}


def start(graph, ticket, run_id="r1"):
    return graph.invoke({"run_id": run_id, "ticket": ticket}, config(run_id))


def test_run_waits_for_a_human_before_acting():
    graph, ledger = make()
    result = start(graph, "A100 arrived broken, refund please")
    assert result["__interrupt__"][0].value["proposal"]["action"] == "refund"
    assert ledger.rows == {}


def test_approval_executes_once_and_rejection_does_nothing():
    graph, ledger = make()
    start(graph, "A100 arrived broken, refund please")
    assert graph.invoke(Command(resume={"approve": True}), config())["outcome"] == "executed"
    assert ledger.get("r1")["amount"] == 1499.0

    start(graph, "A104 is damaged, refund", "r2")
    assert graph.invoke(Command(resume={"approve": False}), config("r2"))["outcome"] == "rejected"
    assert ledger.get("r2") is None


def test_reviewer_edits_cannot_exceed_the_limits():
    graph, ledger = make()
    start(graph, "A100 arrived broken, refund please")
    result = graph.invoke(Command(resume={"approve": True, "amount": 99999}), config())
    assert result["outcome"] == "blocked" and ledger.rows == {}


def test_model_cannot_refund_past_policy():
    proposal = {"action": "refund", "amount": 8999.0, "message": "ok", "reason": "asked"}
    guarded, warnings = guard_proposal(proposal, find_order("A101"))
    assert guarded["action"] == "escalate" and warnings
    late, _ = guard_proposal({**proposal, "amount": 100.0}, find_order("A103"))
    assert late["action"] == "escalate"


class BrokenModel:
    name = "broken"
    calls = 0

    def propose(self, *args):
        BrokenModel.calls += 1
        raise TimeoutError


def test_failing_model_is_retried_then_replaced_by_rules():
    graph, _ = make(planner=BrokenModel())
    result = start(graph, "Where is A102?")
    assert BrokenModel.calls == 2
    assert result["planned_by"] == "rules"
    assert "model unavailable" in result["warnings"][0]


class Gateway:
    def __init__(self, failures):
        self.failures, self.calls = failures, 0

    def __call__(self, run_id, action):
        self.calls += 1
        if self.calls <= self.failures:
            raise GatewayError("timeout")


def test_transient_gateway_error_is_retried():
    gateway = Gateway(failures=2)
    graph, ledger = make(gateway=gateway)
    start(graph, "A100 broken, refund")
    assert graph.invoke(Command(resume={"approve": True}), config())["outcome"] == "executed"
    assert gateway.calls == 3


class CountingPlanner(RulePlanner):
    calls = 0

    def propose(self, *args):
        self.calls += 1
        return super().propose(*args)


def test_failed_run_resumes_from_checkpoint_without_planning_again():
    planner, checkpointer, ledger = CountingPlanner(), InMemorySaver(), MemoryLedger()
    gateway = Gateway(failures=3)
    graph, _ = make(planner, gateway, checkpointer, ledger)
    start(graph, "A100 broken, refund")
    with pytest.raises(GatewayError):
        graph.invoke(Command(resume={"approve": True}), config())
    # A new graph object, as after a process restart, over the same checkpoints.
    restarted, _ = make(planner, gateway, checkpointer, ledger)
    assert restarted.invoke(None, config())["outcome"] == "executed"
    assert planner.calls == 1


def events(response):
    blocks = [b for b in response.text.split("\n\n") if b]
    return [(b.split("\n")[0].removeprefix("event: "), json.loads(b.split("\n")[1].removeprefix("data: ")))
            for b in blocks]


def login(client, name):
    token = client.post("/login", json={"username": name, "password": os.environ[f"{name.upper()}_PASSWORD"]}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_api_streams_steps_and_enforces_roles():
    graph, ledger = make()
    with TestClient(create_app(graph)) as client:
        assert client.post("/runs", json={"ticket": "hello"}).status_code in (401, 403)
        assert client.post("/login", json={"username": "agent", "password": "nope"}).status_code == 401
        stolen = {"username": "reviewer", "password": os.environ["AGENT_PASSWORD"]}
        assert client.post("/login", json=stolen).status_code == 401
        agent, reviewer = login(client, "agent"), login(client, "reviewer")

        stream = events(client.post("/runs", json={"ticket": "A100 broken, refund"}, headers=agent))
        assert [d["node"] for n, d in stream if n == "step"] == ["lookup", "plan", "guard"]
        state = stream[-1][1]
        assert state["status"] == "awaiting_approval"

        url = f"/runs/{state['run_id']}/decision"
        assert client.post(url, json={"approve": True}, headers=agent).status_code == 403
        done = events(client.post(url, json={"approve": True}, headers=reviewer))
        assert done[-1][1]["status"] == "executed"
        assert client.post(url, json={"approve": True}, headers=reviewer).status_code == 409
        assert len(ledger.rows) == 1
        assert client.get("/runs/nope", headers=agent).status_code == 404


def test_proposal_schema_rejects_unknown_actions():
    with pytest.raises(ValueError):
        Proposal(action="delete", message="x", reason="y")
