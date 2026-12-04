import { request } from "./client";

export interface Citation {
  documentId: string;
  chunkId?: number;
  title: string;
  section?: string | null;
  customer?: string | null;
  sourceKey?: string | null;
  docType?: string | null;
  url?: string | null;
}

export interface ChartSpec {
  title?: { text?: string };
  [key: string]: unknown;
}

export interface StepInfo {
  node?: string;
  tool?: string;
  status: string;
  latencyMs?: number;
  summary?: Record<string, unknown>;
  detail?: Record<string, unknown>;
}

export interface AssistantContent {
  text?: string;
  citations?: Citation[];
  charts?: ChartSpec[];
  route?: Record<string, unknown>;
  status?: string;
}

export interface SessionSummary {
  id: string;
  title: string;
  messageCount: number;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface StoredMessage {
  id: string;
  runId: string | null;
  role: "user" | "assistant";
  content: AssistantContent | null;
  createdAt: string | null;
}

export interface SessionDetail {
  id: string;
  title: string;
  messages: StoredMessage[];
}

export interface FinalPayload {
  runId: string;
  status: string;
  usage: { promptTokens: number; completionTokens: number; costCny: number };
  latencyMs: number;
  citations?: Citation[];
  approvalId?: string | null;
}

export type StreamHandler = (event: string, data: Record<string, unknown>) => void;

/** POST /api/chat and dispatch each SSE frame; resolves when the stream ends. */
export async function streamChat(
  body: { message: string; sessionId?: string },
  onEvent: StreamHandler,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch("/api/chat", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok || !response.body) {
    let detail = response.statusText;
    try {
      const payload = await response.json();
      if (typeof payload?.detail === "string") detail = payload.detail;
    } catch {
      /* keep status text */
    }
    throw new Error(detail || `请求失败 (${response.status})`);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let index = buffer.indexOf("\n\n");
    while (index >= 0) {
      const block = buffer.slice(0, index);
      buffer = buffer.slice(index + 2);
      index = buffer.indexOf("\n\n");
      let event = "message";
      const dataLines: string[] = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7).trim();
        else if (line.startsWith("data: ")) dataLines.push(line.slice(6));
      }
      if (!dataLines.length) continue;
      let data: Record<string, unknown> = {};
      try {
        data = JSON.parse(dataLines.join("\n"));
      } catch {
        continue;
      }
      onEvent(event, data);
    }
  }
}

export const chatApi = {
  sessions: (limit = 50) =>
    request<{ sessions: SessionSummary[] }>(`/sessions?limit=${limit}`),

  createSession: (title?: string) =>
    request<{ id: string; title: string }>("/sessions", {
      method: "POST",
      body: JSON.stringify({ title }),
    }),

  session: (id: string) => request<SessionDetail>(`/sessions/${id}`),

  deleteSession: (id: string) =>
    request<{ deleted: boolean }>(`/sessions/${id}`, { method: "DELETE" }),

  stop: (runId: string) =>
    request<{ stopped: boolean; runId: string }>(`/chat/${runId}/stop`, {
      method: "POST",
    }),

  feedback: (runId: string, rating: 1 | -1, reason?: string) =>
    request<{ ok: boolean }>("/feedback", {
      method: "POST",
      body: JSON.stringify({ runId, rating, reason }),
    }),
};
