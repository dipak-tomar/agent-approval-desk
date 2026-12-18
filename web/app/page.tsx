"use client";

import { FormEvent, useState } from "react";
import { login, RunState, stream, StreamEvent } from "../lib/api";

const STEP_LABELS: Record<string, string> = {
  lookup: "Looked up the order",
  plan: "Drafted an action",
  guard: "Checked policy limits",
  approval: "Recorded the decision",
  execute: "Carried out the action",
};

export default function Page() {
  const [session, setSession] = useState<{ token: string; role: string } | null>(null);
  const [ticket, setTicket] = useState("My order A100 arrived broken, I want my money back.");
  const [steps, setSteps] = useState<string[]>([]);
  const [run, setRun] = useState<RunState | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function guarded(work: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "something went wrong");
    } finally {
      setBusy(false);
    }
  }

  function onEvent(event: StreamEvent) {
    if (event.type === "step") setSteps((current) => [...current, STEP_LABELS[event.data.node] ?? event.data.node]);
    if (event.type === "error") setError(event.data.message);
    if (event.type === "state") {
      setRun(event.data);
      setDraft(event.data.proposal?.message ?? "");
    }
  }

  function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void guarded(async () => setSession(await login(String(form.get("username")), String(form.get("password")))));
  }

  function start(event: FormEvent) {
    event.preventDefault();
    setSteps([]);
    setRun(null);
    void guarded(() => stream("/runs", session!.token, { ticket }, onEvent));
  }

  const decide = (approve: boolean) =>
    guarded(() =>
      stream(`/runs/${run!.run_id}/decision`, session!.token, { approve, message: approve ? draft : null }, onEvent),
    );

  const resume = () => guarded(() => stream(`/runs/${run!.run_id}/resume`, session!.token, undefined, onEvent));

  if (!session) {
    return (
      <main>
        <h1>Approval desk</h1>
        <form onSubmit={signIn} className="card">
          <label>
            Username
            <input name="username" defaultValue="reviewer" autoComplete="username" />
          </label>
          <label>
            Password
            <input name="password" type="password" autoComplete="current-password" required />
          </label>
          <button disabled={busy}>Sign in</button>
          {error && <p role="alert">{error}</p>}
        </form>
      </main>
    );
  }

  return (
    <main>
      <h1>Approval desk</h1>
      <p>Signed in as {session.role}. All orders are synthetic.</p>
      <form onSubmit={start} className="card">
        <label>
          Support ticket
          <textarea value={ticket} onChange={(e) => setTicket(e.target.value)} rows={3} maxLength={2000} />
        </label>
        <button disabled={busy || ticket.trim().length < 3}>Run agent</button>
      </form>

      <ol aria-live="polite">
        {steps.map((step, index) => (
          <li key={index}>{step}</li>
        ))}
        {busy && <li className="muted">Working…</li>}
      </ol>
      {error && <p role="alert">{error}</p>}

      {run?.proposal && (
        <section className="card" aria-label="Proposed action">
          <h2>
            {run.proposal.action}
            {run.proposal.action === "refund" ? ` ₹${run.proposal.amount}` : ""}
          </h2>
          <p className="muted">
            {run.proposal.reason} · planned by {run.planned_by} · {run.status.replace("_", " ")}
          </p>
          {run.warnings?.map((warning) => (
            <p key={warning} role="alert">
              {warning}
            </p>
          ))}
          <label>
            Message to the customer
            <textarea value={draft} onChange={(e) => setDraft(e.target.value)} rows={3}
              disabled={run.status !== "awaiting_approval"} />
          </label>
          {run.status === "awaiting_approval" &&
            (session.role === "reviewer" ? (
              <div className="row">
                <button onClick={() => decide(true)} disabled={busy || !draft.trim()}>
                  Approve
                </button>
                <button onClick={() => decide(false)} disabled={busy} className="secondary">
                  Reject
                </button>
              </div>
            ) : (
              <p>Waiting for a reviewer.</p>
            ))}
          {run.status === "failed" && session.role === "reviewer" && (
            <button onClick={resume} disabled={busy}>
              Resume run
            </button>
          )}
        </section>
      )}
    </main>
  );
}
