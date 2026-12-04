import { query, request } from "./client";
import type {
  KnowledgeDocuments,
  KnowledgeSearch,
  KnowledgeStats,
} from "./knowledge";

export const knowledgeApi = {
  search: (q: string, limit = 8) =>
    request<KnowledgeSearch>(`/knowledge/search${query({ q, limit: String(limit) })}`),

  documents: (params: { search?: string; doc_type?: string; limit?: number }) =>
    request<KnowledgeDocuments>(
      `/knowledge/documents${query({
        search: params.search,
        doc_type: params.doc_type,
        limit: params.limit ? String(params.limit) : undefined,
      })}`,
    ),

  stats: () => request<KnowledgeStats>("/knowledge/stats"),
};
