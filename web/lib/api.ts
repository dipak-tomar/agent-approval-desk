export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8100";

export type Proposal = { action: "refund" | "reply" | "escalate"; amount: number; message: string; reason: string };

export type RunState = {
  run_id: string;
  status: "awaiting_approval" | "executed" | "already_executed" | "rejected" | "blocked" | "failed";
  proposal?: Proposal;
  planned_by?: string;
  warnings?: string[];
};

export type StreamEvent =
  | { type: "run"; data: { run_id: string } }
  | { type: "step"; data: { node: string; update: Record<string, unknown> } }
  | { type: "error"; data: { message: string } }
  | { type: "state"; data: RunState };

async function request(path: string, token: string | null, body?: unknown, signal?: AbortSignal) {
  const response = await fetch(API + path, {
    method: "POST",
    signal,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(typeof detail.detail === "string" ? detail.detail : `request failed (${response.status})`);
  }
  return response;
}

export async function login(username: string, password: string): Promise<{ token: string; role: string }> {
  return (await request("/login", null, { username, password })).json();
}

/** POST and read the server-sent events. EventSource cannot send an Authorization header. */
export async function stream(
  path: string,
  token: string,
  body: unknown,
  onEvent: (event: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await request(path, token, body, signal);
  if (!response.body) throw new Error("no response stream");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      const type = block.match(/^event: (.+)$/m)?.[1];
      const data = block.match(/^data: (.+)$/m)?.[1];
      if (type && data) onEvent({ type, data: JSON.parse(data) } as StreamEvent);
    }
  }
}
