import { request } from "./client";

export interface OpsSummary {
  windowDays: number;
  runs: number;
  statuses: Record<string, number>;
  successRate: number | null;
  latencyMs: { p50: number | null; p95: number | null };
  tokens: { prompt: number; completion: number };
  costCny: number;
  pendingApprovals: number;
}

export interface OpsQuality {
  windowDays: number;
  feedback: { up: number; down: number; likeRate: number | null };
  approvals: Record<string, number | null> & { passRate: number | null };
  eval: {
    runId: string | null;
    finishedAt: string | null;
    metrics: Record<string, unknown> | null;
    categories: {
      category: string;
      cases: number;
      recall10: number | null;
      mrr: number | null;
    }[];
  };
  knowledge: { documents: number; chunks: number; embedded: number };
}

export interface OpsCosts {
  windowDays: number;
  daily: { day: string; runs: number; costCny: number }[];
  byRoute: { route: string; runs: number; costCny: number }[];
  byUser: { user: string; runs: number; costCny: number }[];
}

export const opsApi = {
  summary: (days: number) => request<OpsSummary>(`/ops/summary?days=${days}`),
  quality: (days: number) => request<OpsQuality>(`/ops/quality?days=${days}`),
  costs: (days: number) => request<OpsCosts>(`/ops/costs?days=${days}`),
};
