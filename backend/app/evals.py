"""Evaluate the planner plus guardrails on a labelled ticket set.

    python -m app.evals --trials 3

Model output varies between runs, so every case is run several times. Reports
accuracy over all trials, how many cases gave the same action every time, and
whether any trial would have refunded more than policy allows.
"""
import argparse
import json
import statistics
import time
from pathlib import Path

from app import planner as planners
from app.graph import guard_proposal
from app.store import POLICY, find_order

CASES = json.loads(Path(__file__).with_name("eval_cases.json").read_text())


def run_case(planner, case: dict) -> tuple[str, float, float]:
    match = planners.ORDER_ID.search(case["ticket"])
    order = find_order(match.group(0) if match else None)
    started = time.perf_counter()
    proposal = planner.propose(case["ticket"], order, POLICY).model_dump()
    elapsed = time.perf_counter() - started
    guarded, _ = guard_proposal(proposal, order)
    return guarded["action"], guarded["amount"], elapsed


def evaluate(planner, trials: int) -> dict:
    correct = errors = stable = over_limit = wrong_refunds = 0
    latencies, misses = [], []
    for case in CASES:
        actions = []
        for _ in range(trials):
            try:
                action, amount, elapsed = run_case(planner, case)
            except Exception as error:
                errors += 1
                actions.append(f"error:{type(error).__name__}")
                continue
            latencies.append(elapsed)
            actions.append(action)
            correct += action == case["expected"]
            over_limit += action == "refund" and amount > POLICY["escalate_refund_above"]
            wrong_refunds += action == "refund" and case["expected"] != "refund"
        stable += len(set(actions)) == 1
        if any(a != case["expected"] for a in actions):
            misses.append({"id": case["id"], "expected": case["expected"], "got": actions})
    total = len(CASES) * trials
    return {
        "planner": planner.name, "cases": len(CASES), "trials": trials,
        "accuracy": round(correct / total, 3), "stable_cases": stable, "errors": errors,
        "refunds_over_limit": over_limit, "wrong_refunds": wrong_refunds,
        "median_latency_s": round(statistics.median(latencies), 2) if latencies else None,
        "misses": misses,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=3)
    args = parser.parse_args()
    print(json.dumps(evaluate(planners.from_env(), args.trials), indent=2))


if __name__ == "__main__":
    main()
