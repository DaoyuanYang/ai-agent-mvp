export interface KnowledgeHit {
  documentId: string;
  chunkId: number;
  title: string;
  section: string | null;
  customer: string | null;
  sourceKey: string;
  docType: string;
  url: string | null;
  score: number;
  routes: string[];
  snippet: string;
}

export interface KnowledgeSearch {
  query: string;
  count: number;
  results: KnowledgeHit[];
}

export interface KnowledgeDocument {
  id: string;
  title: string;
  docType: string;
  customer: string | null;
  visibility: string;
  sourceKey: string;
  url: string | null;
  status: string;
  chunkCount: number;
  indexedAt: string | null;
  updatedAt: string | null;
}

export interface KnowledgeDocuments {
  total: number;
  items: KnowledgeDocument[];
}

export interface KnowledgeStats {
  documents: number;
  chunks: number;
  embeddedChunks: number;
  byType: Record<string, number>;
  lastIndexedAt: string | null;
}
