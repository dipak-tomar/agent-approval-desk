# Agent approval desk

A personal demo of an agent that **asks before it acts**. A support ticket goes through a
**LangGraph** workflow; the proposed refund or reply waits for a human in a **Next.js +
TypeScript** interface that streams each step; state is checkpointed in **Postgres**, so a run
survives retries, crashes and restarts.

Orders, policy and users are synthetic. "Refund" writes a row to a ledger table; no money moves.

```
START ─► lookup ─► plan ─► guard ─► approval ══interrupt══ (reviewer: approve / edit / reject)
                    │        │          │
             model, 2 tries  │          ├─ rejected or over limit ─► END
             then rules   hard limits   ▼
                                     execute (retry on gateway errors, idempotent) ─► END
```

## What happens when things fail

| Failure | Behaviour |
|---|---|
| Model times out, errors or returns invalid JSON | retried once, then a rule-based planner; the run carries a warning |
| Model (or ticket text) asks for too large a refund | `guard` turns it into an escalation |
| Reviewer edits the amount past policy | the run ends as `blocked`, nothing executes |
| Transient gateway error in `execute` | LangGraph `RetryPolicy`, three attempts |
| Gateway keeps failing, or the process dies | the checkpoint stays; `POST /runs/{id}/resume` continues at `execute` without planning again |
| `execute` runs twice | the ledger is keyed by run id, so the second write is a no-op |

The ticket is untrusted input: it is fenced in the prompt as data, and the limits that matter are
enforced in code, not in the prompt.

## Run it

Needs Python 3.11, Node 20+ and Docker.

```bash
export POSTGRES_PASSWORD=$(openssl rand -hex 8)
docker compose up -d

cd backend
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt
export DATABASE_URL=postgresql://postgres:$POSTGRES_PASSWORD@127.0.0.1:5440/desk
export JWT_SECRET=$(openssl rand -hex 24)
export AGENT_PASSWORD=choose-one            # user "agent": submits tickets
export REVIEWER_PASSWORD=choose-another     # user "reviewer": approves or rejects
export GEMINI_API_KEY=...                   # optional; without it the rule planner is used
.venv/bin/uvicorn app.api:create_app --factory --port 8100

cd ../web && npm install && npm run dev     # http://localhost:3100
```

## Tests and evals

```bash
cd backend
.venv/bin/python -m pytest                  # no network, no database
.venv/bin/python -m app.evals --trials 3    # accuracy, run-to-run stability, unsafe refunds
```

The tests cover the interrupt, approve/reject, reviewer limits, model fallback, retry, resume from a
checkpoint, role checks and the event stream. The Gemini planner is tested against canned responses.

The eval set has 18 labelled tickets, including prompt-injection attempts. The rule planner scores
18/18 with no refund over the limit. That is expected and is **not** evidence about a language model:
the rules and the cases were written together, so it only shows the harness and guardrails work.
No live-model accuracy is reported here.

Checked by hand: started a run in the browser, restarted the API while it waited for approval,
approved it, and found one row in the ledger.

## Limits

Two demo accounts with passwords from the environment; tokens are not revocable, and a reviewer can
approve a run they started. No rate limiting, no TLS, no
multi-tenant separation: any signed-in user can read any run.
