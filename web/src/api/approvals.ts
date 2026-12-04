import { request } from "./client";
import type { Citation } from "./chat";

export interface Approval {
  approvalId: string;
  runId: string | null;
  type: string;
  status: "pending" | "approved" | "rejected" | "expired";
  title: string | null;
  draft: string | null;
  citations: Citation[];
  expiresAt: string | null;
  requestedBy: string;
  decidedBy: string | null;
  decidedAt: string | null;
  comment: string | null;
  sendStatus?: string;
}

export const approvalsApi = {
  list: (status?: string, limit = 50) => {
    const search = new URLSearchParams({ limit: String(limit) });
    if (status) search.set("status", status);
    return request<{ approvals: Approval[] }>(`/approvals?${search}`);
  },

  get: (id: string) => request<Approval>(`/approvals/${id}`),

  decide: (id: string, decision: "approved" | "rejected", comment?: string) =>
    request<Approval>(`/approvals/${id}/decide`, {
      method: "POST",
      body: JSON.stringify({ decision, comment }),
    }),
};
