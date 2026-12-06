import { useEffect, useState } from "react";
import type {
  KnowledgeDocument,
  KnowledgeHit,
  KnowledgeStats,
} from "../api/knowledge";
import { knowledgeApi } from "../api/knowledgeClient";
import { EmptyState, PageHeader, Spinner } from "../components/ui";
import { fmtDate } from "../lib/format";

const DOC_TYPE_LABEL: Record<string, string> = {
  customer_overview: "客户全景",
  topic: "专题",
  report: "报告",
  general: "通用",
};

const VISIBILITY_STYLE: Record<string, string> = {
  customer: "bg-indigo-50 text-indigo-700",
  team: "bg-sky-50 text-sky-700",
  public: "bg-emerald-50 text-emerald-700",
};

const VISIBILITY_LABEL: Record<string, string> = {
  customer: "客户级",
  team: "团队级",
  public: "公开",
};

export default function KnowledgePage() {
  const [stats, setStats] = useState<KnowledgeStats | null>(null);
  const [query, setQuery] = useState("");
  const [submitted, setSubmitted] = useState("");
  const [hits, setHits] = useState<KnowledgeHit[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState("");

  const [docSearch, setDocSearch] = useState("");
  const [docType, setDocType] = useState("");
  const [documents, setDocuments] = useState<KnowledgeDocument[] | null>(null);

  useEffect(() => {
    knowledgeApi.stats().then(setStats).catch(() => undefined);
  }, []);

  useEffect(() => {
    let cancelled = false;
    knowledgeApi
      .documents({ search: docSearch || undefined, doc_type: docType || undefined, limit: 100 })
      .then((res) => !cancelled && setDocuments(res.items))
      .catch(() => !cancelled && setDocuments([]));
    return () => {
      cancelled = true;
    };
  }, [docSearch, docType]);

  const runSearch = async (event: React.FormEvent) => {
    event.preventDefault();
    const q = query.trim();
    if (!q) return;
    setSearching(true);
    setSearchError("");
    setSubmitted(q);
    try {
      const res = await knowledgeApi.search(q, 10);
      setHits(res.results);
    } catch (err) {
      setSearchError(err instanceof Error ? err.message : "检索失败");
      setHits([]);
    } finally {
      setSearching(false);
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader
        title="知识库"
        subtitle={
          stats
            ? `${stats.documents} 篇文档 · ${stats.chunks} 个切块 · 已向量化 ${stats.embeddedChunks} · 最后索引 ${fmtDate(stats.lastIndexedAt)}`
            : "客户全景文档与团队专题的混合检索"
        }
      />

      <div className="card p-4">
        <form className="flex gap-2" onSubmit={runSearch}>
          <input
            className="input flex-1"
            placeholder="问点什么，例如：星海科技有限公司的 AI 使用现状 / 额度 burn rate 判断标准"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <button type="submit" className="btn-primary" disabled={searching}>
            {searching ? "检索中…" : "检索"}
          </button>
        </form>
        <div className="mt-2 text-[11px] text-slate-400">
          向量 + 关键词 + 子串三路召回，RRF 融合；结果按当前账号的客户权限过滤。
        </div>
      </div>

      {searchError && <div className="card p-4 text-sm text-rose-600">{searchError}</div>}

      {hits !== null && (
        <div className="space-y-3">
          <div className="text-xs text-slate-400">
            「{submitted}」命中 {hits.length} 条
          </div>
          {hits.length === 0 && (
            <div className="card">
              <EmptyState
                title="没有命中内容"
                hint="换个说法，或确认对应客户的全景文档已索引。"
              />
            </div>
          )}
          {hits.map((hit, index) => (
            <div key={hit.chunkId} className="card p-4">
              <div className="flex flex-wrap items-baseline gap-2">
                <span className="text-xs font-medium text-slate-300">#{index + 1}</span>
                <span className="text-sm font-semibold text-slate-800">{hit.title}</span>
                {hit.customer && (
                  <span className="chip bg-slate-100 text-slate-600">{hit.customer}</span>
                )}
                <span className="chip bg-indigo-50 text-indigo-600">
                  {DOC_TYPE_LABEL[hit.docType] ?? hit.docType}
                </span>
                <span className="ml-auto text-[11px] tabular-nums text-slate-300">
                  score {hit.score.toFixed(4)}
                </span>
              </div>
              {hit.section && (
                <div className="mt-1 text-[11px] text-slate-400">§ {hit.section}</div>
              )}
              <p className="mt-2 whitespace-pre-wrap text-xs leading-relaxed text-slate-600 line-clamp-4">
                {hit.snippet}
              </p>
              <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
                {hit.routes.map((route) => (
                  <span key={route} className="chip bg-slate-50 text-slate-400">
                    {route}
                  </span>
                ))}
                <span className="ml-auto truncate">{hit.sourceKey}</span>
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="card overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-4 py-3">
          <h2 className="text-sm font-semibold text-slate-800">文档</h2>
          <div className="flex gap-2">
            <select
              className="input py-1.5 text-xs"
              value={docType}
              onChange={(event) => setDocType(event.target.value)}
            >
              <option value="">全部类型</option>
              <option value="customer_overview">客户全景</option>
              <option value="topic">专题</option>
              <option value="report">报告</option>
            </select>
            <input
              className="input w-48 py-1.5 text-xs"
              placeholder="搜索标题 / 客户…"
              value={docSearch}
              onChange={(event) => setDocSearch(event.target.value)}
            />
          </div>
        </div>
        {documents === null ? (
          <Spinner label="加载文档…" />
        ) : documents.length === 0 ? (
          <EmptyState title="暂无文档" hint="先运行 scripts.index_knowledge 导入语料。" />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-slate-100 text-left text-[11px] uppercase tracking-wide text-slate-400">
                  <th className="px-4 py-2.5 font-medium">文档</th>
                  <th className="px-4 py-2.5 font-medium">类型</th>
                  <th className="px-4 py-2.5 font-medium">客户</th>
                  <th className="px-4 py-2.5 font-medium">可见性</th>
                  <th className="px-4 py-2.5 font-medium">切块</th>
                  <th className="px-4 py-2.5 font-medium">索引时间</th>
                </tr>
              </thead>
              <tbody>
                {documents.map((document) => (
                  <tr
                    key={document.id}
                    className="border-b border-slate-50 last:border-0 hover:bg-slate-50/60"
                  >
                    <td className="max-w-[360px] px-4 py-2.5">
                      <div className="truncate font-medium text-slate-700">{document.title}</div>
                      <div className="truncate text-[11px] text-slate-400">
                        {document.sourceKey}
                      </div>
                    </td>
                    <td className="px-4 py-2.5 text-xs text-slate-500">
                      {DOC_TYPE_LABEL[document.docType] ?? document.docType}
                    </td>
                    <td className="px-4 py-2.5 text-xs text-slate-500">
                      {document.customer ?? "—"}
                    </td>
                    <td className="px-4 py-2.5">
                      <span
                        className={`chip ${VISIBILITY_STYLE[document.visibility] ?? "bg-slate-100 text-slate-500"}`}
                      >
                        {VISIBILITY_LABEL[document.visibility] ?? document.visibility}
                      </span>
                    </td>
                    <td className="px-4 py-2.5 tabular-nums text-xs text-slate-500">
                      {document.chunkCount}
                    </td>
                    <td className="px-4 py-2.5 text-xs text-slate-400">
                      {fmtDate(document.indexedAt)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
