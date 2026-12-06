import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import EChart from "../components/EChart";
import { api } from "../api/client";
import { chatApi, streamChat } from "../api/chat";
import type {
  ChartSpec,
  Citation,
  SessionSummary,
  StepInfo,
  StoredMessage,
} from "../api/chat";
import { EmptyState, Spinner } from "../components/ui";
import { fmtNumber } from "../lib/format";

interface UserMessage {
  kind: "user";
  id: string;
  text: string;
}

interface AssistantMessage {
  kind: "assistant";
  id: string;
  runId: string | null;
  text: string;
  reasoning: string;
  citations: Citation[];
  charts: ChartSpec[];
  steps: StepInfo[];
  status: "streaming" | "done" | "stopped" | "failed" | "waiting_approval";
  error?: string;
  approvalId?: string | null;
  usage?: { promptTokens: number; completionTokens: number; costCny: number };
  latencyMs?: number;
}

type UiMessage = UserMessage | AssistantMessage;

const EXAMPLE_FALLBACK = "某客户";

function buildSuggestions(exampleName: string): string[] {
  return [
    `${exampleName}上个月妙搭用了多少？为什么掉了？`,
    "未来 30 天哪些客户额度会超用？",
    `给我一份${exampleName}的续约风险报告`,
    "画一下这 20 家客户的 90 天用量趋势",
  ];
}

const STEP_LABEL: Record<string, string> = {
  rag_search: "知识检索",
  get_customer_360: "客户全景",
  query_usage: "用量查询",
  get_quota_alerts: "额度预警",
  forecast_usage: "用量预测",
  score_opportunity: "商机测算",
  portfolio_health: "客户分层",
  run_sql: "SQL 查询",
};

function inlineRich(text: string, citations: Citation[], keyPrefix: string) {
  const parts = text.split(/(\*\*[^*]+\*\*|\[\d+\])/g);
  return parts.map((part, index) => {
    const key = `${keyPrefix}-${index}`;
    if (!part) return null;
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={key} className="font-semibold text-fg">
          {part.slice(2, -2)}
        </strong>
      );
    }
    const cite = part.match(/^\[(\d+)\]$/);
    if (cite) {
      const item = citations[Number(cite[1]) - 1];
      if (!item) return <span key={key}>{part}</span>;
      const title = `[${cite[1]}] ${item.title}${item.section ? ` · ${item.section}` : ""}`;
      return item.url ? (
        <a
          key={key}
          href={item.url}
          target="_blank"
          rel="noreferrer"
          title={title}
          className="mx-0.5 inline-flex h-4 min-w-4 items-center justify-center rounded bg-accent-soft px-1 align-super text-[10px] font-medium text-accent hover:bg-accent-soft-strong"
        >
          {cite[1]}
        </a>
      ) : (
        <span
          key={key}
          title={title}
          className="mx-0.5 inline-flex h-4 min-w-4 items-center justify-center rounded bg-surface-sunken px-1 align-super text-[10px] font-medium text-fg-subtle"
        >
          {cite[1]}
        </span>
      );
    }
    return <span key={key}>{part}</span>;
  });
}

function RichText({ text, citations }: { text: string; citations: Citation[] }) {
  const lines = text.split("\n");
  const nodes: React.ReactNode[] = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    const key = `line-${index}`;
    if (line.trim().startsWith("|")) {
      const group: string[] = [];
      while (index < lines.length && lines[index].trim().startsWith("|")) {
        group.push(lines[index]);
        index += 1;
      }
      const rows = group
        .filter((row) => !/^\s*\|[\s:|-]+\|\s*$/.test(row))
        .map((row) =>
          row
            .trim()
            .replace(/^\|/, "")
            .replace(/\|$/, "")
            .split("|")
            .map((cell) => cell.trim()),
        );
      if (rows.length > 0) {
        nodes.push(
          <div key={key} className="overflow-x-auto">
            <table className="my-1 w-full border-collapse text-[12px]">
              <thead>
                <tr className="border-b border-line text-[11px] text-fg-faint">
                  {rows[0].map((cell, cellIndex) => (
                    <th key={cellIndex} className="px-2 py-1 text-left font-medium">
                      {inlineRich(cell, citations, `${key}-h-${cellIndex}`)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-line-subtle">
                {rows.slice(1).map((row, rowIndex) => (
                  <tr key={rowIndex}>
                    {row.map((cell, cellIndex) => (
                      <td key={cellIndex} className="px-2 py-1 text-fg-muted">
                        {inlineRich(cell, citations, `${key}-${rowIndex}-${cellIndex}`)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>,
        );
      }
      continue;
    }
    index += 1;
    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      const level = heading[1].length;
      const size = level <= 2 ? "text-[15px]" : "text-[14px]";
      nodes.push(
        <div key={key} className={`${size} pt-1.5 font-semibold text-fg`}>
          {inlineRich(heading[2], citations, key)}
        </div>,
      );
      continue;
    }
    const bullet = line.match(/^\s*[-*]\s+(.*)$/);
    if (bullet) {
      nodes.push(
        <div key={key} className="flex gap-2 pl-1">
          <span className="mt-[9px] h-1 w-1 shrink-0 rounded-full bg-fg-faint" />
          <div>{inlineRich(bullet[1], citations, key)}</div>
        </div>,
      );
      continue;
    }
    const numbered = line.match(/^\s*(\d+)[.、]\s+(.*)$/);
    if (numbered) {
      nodes.push(
        <div key={key} className="flex gap-2 pl-1">
          <span className="min-w-4 text-xs font-medium text-fg-faint">{numbered[1]}.</span>
          <div>{inlineRich(numbered[2], citations, key)}</div>
        </div>,
      );
      continue;
    }
    if (!line.trim()) {
      nodes.push(<div key={key} className="h-1" />);
      continue;
    }
    nodes.push(<div key={key}>{inlineRich(line, citations, key)}</div>);
  }
  return <div className="space-y-1.5 text-[13.5px] leading-relaxed text-fg-muted">{nodes}</div>;
}

function StepChips({ steps }: { steps: StepInfo[] }) {
  if (!steps.length) return null;
  return (
    <div className="flex flex-wrap gap-1.5">
      {steps.map((step, index) => {
        const running = step.status === "start";
        const errorText =
          step.summary && typeof step.summary.error === "string"
            ? step.summary.error
            : "";
        const error = Boolean(errorText);
        const label =
          step.node === "router"
            ? `路由 · ${String((step.detail as { intent?: string } | undefined)?.intent ?? "")}`
            : STEP_LABEL[step.tool ?? ""] ?? step.tool ?? step.node ?? "步骤";
        return (
          <span
            key={`${label}-${index}`}
            className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] ${
              error
                ? "border-rose-200 bg-rose-50 text-rose-600 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
                : running
                  ? "border-accent-line bg-accent-soft text-accent"
                  : "border-line bg-surface-muted text-fg-subtle"
            }`}
          >
            {running && (
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />
            )}
            {label}
            {!running && step.latencyMs !== undefined && (
              <span className="text-fg-faint">{step.latencyMs}ms</span>
            )}
            {error && (
              <span className="max-w-[220px] truncate" title={errorText}>
                · {errorText}
              </span>
            )}
          </span>
        );
      })}
    </div>
  );
}

function AssistantBubble({ message }: { message: AssistantMessage }) {
  const [feedback, setFeedback] = useState<0 | 1 | -1>(0);
  const [showReasoning, setShowReasoning] = useState(false);
  const [showCitations, setShowCitations] = useState(false);
  const hasBody = Boolean(message.text.trim());

  const rate = async (value: 1 | -1) => {
    if (!message.runId || feedback !== 0) return;
    setFeedback(value);
    await chatApi.feedback(message.runId, value).catch(() => undefined);
  };

  return (
    <div className="flex gap-3">
      <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-indigo-600 text-[11px] font-semibold text-white">
        AI
      </div>
      <div className="min-w-0 flex-1 space-y-2.5">
        <StepChips steps={message.steps} />
        {message.reasoning && (
          <button
            onClick={() => setShowReasoning((value) => !value)}
            className="text-[11px] text-fg-faint hover:text-fg-muted"
          >
            {showReasoning ? "收起思考过程" : "查看思考过程"}
          </button>
        )}
        {showReasoning && (
          <div className="whitespace-pre-wrap rounded-lg bg-surface-muted p-3 text-[11.5px] leading-relaxed text-fg-faint">
            {message.reasoning}
          </div>
        )}
        {hasBody && <RichText text={message.text} citations={message.citations} />}
        {!hasBody && message.status === "streaming" && (
          <div className="flex items-center gap-2 text-xs text-fg-faint">
            <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-line border-t-accent" />
            正在生成…
          </div>
        )}
        {message.charts.map((chart, index) => (
          <div key={`chart-${index}`} className="card p-2">
            <EChart option={chart} height={260} />
          </div>
        ))}
        {message.citations.length > 0 && (
          <div className="rounded-lg border border-line-subtle bg-surface-muted p-2.5">
            <button
              onClick={() => setShowCitations((value) => !value)}
              className="text-[11px] font-medium text-fg-subtle hover:text-fg-muted"
            >
              引用 {message.citations.length} 条 · {showCitations ? "收起" : "展开"}
            </button>
            {showCitations && (
              <ol className="mt-1.5 space-y-1">
                {message.citations.map((citation, index) => (
                  <li key={citation.documentId + index} className="text-[11.5px] text-fg-subtle">
                    <span className="mr-1 text-fg-faint">[{index + 1}]</span>
                    {citation.url ? (
                      <a
                        href={citation.url}
                        target="_blank"
                        rel="noreferrer"
                        className="text-accent hover:underline"
                      >
                        {citation.title}
                      </a>
                    ) : (
                      <span>{citation.title}</span>
                    )}
                    {citation.section && (
                      <span className="text-fg-faint"> · {citation.section}</span>
                    )}
                    {citation.customer && (
                      <span className="text-fg-faint"> · {citation.customer}</span>
                    )}
                  </li>
                ))}
              </ol>
            )}
          </div>
        )}
        {message.approvalId && (
          <div className="alert-warning flex items-center justify-between gap-3 px-3 py-2.5">
            <div className="text-xs">
              报告草稿已生成，需审批后才能对外发送。
            </div>
            <Link
              to={`/approvals?id=${message.approvalId}`}
              className="shrink-0 rounded-md bg-amber-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-amber-500"
            >
              去审批
            </Link>
          </div>
        )}
        {message.error && (
          <div className="alert-danger px-3 py-2 text-xs">
            {message.error}
          </div>
        )}
        {message.status !== "streaming" && (
          <div className="flex items-center gap-3 text-[11px] text-fg-faint">
            {message.status === "stopped" && <span>已停止</span>}
            {message.status === "failed" && <span className="text-rose-500 dark:text-rose-400">生成失败</span>}
            {message.status === "waiting_approval" && <span>等待审批</span>}
            {message.latencyMs !== undefined && <span>{(message.latencyMs / 1000).toFixed(1)}s</span>}
            {message.usage && message.usage.completionTokens > 0 && (
              <span>{fmtNumber(message.usage.promptTokens + message.usage.completionTokens)} tokens</span>
            )}
            <span className="flex-1" />
            <button
              onClick={() => rate(1)}
              disabled={feedback !== 0}
              className={`rounded px-1.5 py-0.5 hover:bg-surface-sunken ${
                feedback === 1 ? "text-emerald-600 dark:text-emerald-400" : "text-fg-faint"
              }`}
              title="答案有帮助"
            >
              👍
            </button>
            <button
              onClick={() => rate(-1)}
              disabled={feedback !== 0}
              className={`rounded px-1.5 py-0.5 hover:bg-surface-sunken ${
                feedback === -1 ? "text-rose-600 dark:text-rose-400" : "text-fg-faint"
              }`}
              title="答案有问题"
            >
              👎
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

function toUiMessages(rows: StoredMessage[]): UiMessage[] {
  return rows.map((row) => {
    if (row.role === "user") {
      return { kind: "user" as const, id: row.id, text: row.content?.text ?? "" };
    }
    const content = row.content ?? {};
    return {
      kind: "assistant" as const,
      id: row.id,
      runId: row.runId,
      text: content.text ?? "",
      reasoning: "",
      citations: content.citations ?? [],
      charts: content.charts ?? [],
      steps: [],
      status: (content.status as AssistantMessage["status"]) ?? "done",
    };
  });
}

export default function ChatPage() {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [sessionsLoading, setSessionsLoading] = useState(true);
  const [exampleName, setExampleName] = useState(EXAMPLE_FALLBACK);
  const suggestions = useMemo(() => buildSuggestions(exampleName), [exampleName]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [loadingSession, setLoadingSession] = useState(false);
  const controllerRef = useRef<AbortController | null>(null);
  const runIdRef = useRef<string | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const refreshSessions = useCallback(async () => {
    try {
      const res = await chatApi.sessions();
      setSessions(res.sessions);
    } catch {
      /* session list is non-critical */
    } finally {
      setSessionsLoading(false);
    }
  }, []);

  useEffect(() => {
    refreshSessions();
  }, [refreshSessions]);

  useEffect(() => {
    let cancelled = false;
    api
      .customers()
      .then((res) => {
        const first = res.customers[0]?.name;
        if (!cancelled && first) setExampleName(first);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  useEffect(() => () => controllerRef.current?.abort(), []);

  const patchAssistant = useCallback(
    (id: string, patch: (message: AssistantMessage) => void) => {
      setMessages((prev) =>
        prev.map((item) => {
          if (item.kind !== "assistant" || item.id !== id) return item;
          const next: AssistantMessage = {
            ...item,
            citations: [...item.citations],
            charts: [...item.charts],
            steps: item.steps.map((step) => ({ ...step })),
          };
          patch(next);
          return next;
        }),
      );
    },
    [],
  );

  const openSession = async (id: string) => {
    if (streaming) return;
    setActiveId(id);
    setLoadingSession(true);
    try {
      const detail = await chatApi.session(id);
      setMessages(toUiMessages(detail.messages));
    } catch {
      setMessages([]);
    } finally {
      setLoadingSession(false);
    }
  };

  const newSession = () => {
    if (streaming) return;
    setActiveId(null);
    setMessages([]);
    setInput("");
    textareaRef.current?.focus();
  };

  const deleteSession = async (id: string, event: React.MouseEvent) => {
    event.stopPropagation();
    await chatApi.deleteSession(id).catch(() => undefined);
    setSessions((prev) => prev.filter((item) => item.id !== id));
    if (activeId === id) newSession();
  };

  const send = async (text?: string) => {
    const question = (text ?? input).trim();
    if (!question || streaming) return;
    setInput("");
    const uid = `u-${Date.now()}`;
    const aid = `a-${Date.now()}`;
    const assistant: AssistantMessage = {
      kind: "assistant",
      id: aid,
      runId: null,
      text: "",
      reasoning: "",
      citations: [],
      charts: [],
      steps: [],
      status: "streaming",
    };
    setMessages((prev) => [
      ...prev,
      { kind: "user", id: uid, text: question },
      assistant,
    ]);
    setStreaming(true);
    const controller = new AbortController();
    controllerRef.current = controller;
    runIdRef.current = null;

    try {
      await streamChat(
        { message: question, sessionId: activeId ?? undefined },
        (event, data) => {
          if (event === "session") {
            const sessionId = String(data.sessionId ?? "");
            if (sessionId) setActiveId(sessionId);
            if (data.runId) {
              runIdRef.current = String(data.runId);
              patchAssistant(aid, (message) => {
                message.runId = String(data.runId);
              });
            }
          } else if (event === "step") {
            const step = data as unknown as StepInfo;
            patchAssistant(aid, (message) => {
              if (step.status === "start") {
                message.steps.push(step);
                return;
              }
              const started = message.steps.findIndex(
                (item) => item.tool === step.tool && item.status === "start",
              );
              if (started >= 0) message.steps[started] = { ...message.steps[started], ...step };
              else message.steps.push(step);
            });
          } else if (event === "token") {
            const chunk = String(data.content ?? "");
            patchAssistant(aid, (message) => {
              if (data.kind === "reasoning") message.reasoning += chunk;
              else message.text += chunk;
            });
          } else if (event === "citation") {
            const citation = data as unknown as Citation;
            patchAssistant(aid, (message) => {
              const exists = message.citations.some(
                (item) =>
                  item.documentId === citation.documentId &&
                  item.section === citation.section,
              );
              if (!exists) message.citations.push(citation);
            });
          } else if (event === "chart") {
            const option = data.option as ChartSpec | undefined;
            if (option) {
              patchAssistant(aid, (message) => {
                message.charts.push(option);
              });
            }
          } else if (event === "approval_required") {
            patchAssistant(aid, (message) => {
              message.approvalId = data.approvalId ? String(data.approvalId) : null;
            });
          } else if (event === "error") {
            patchAssistant(aid, (message) => {
              message.error = String(data.message ?? "生成失败");
            });
          } else if (event === "final") {
            patchAssistant(aid, (message) => {
              message.status = (data.status as AssistantMessage["status"]) ?? "done";
              message.latencyMs = Number(data.latencyMs ?? 0);
              message.usage = data.usage as AssistantMessage["usage"];
              if (data.approvalId) message.approvalId = String(data.approvalId);
              const citations = (data.citations as Citation[] | undefined) ?? [];
              for (const citation of citations) {
                const exists = message.citations.some(
                  (item) =>
                    item.documentId === citation.documentId &&
                    item.section === citation.section,
                );
                if (!exists) message.citations.push(citation);
              }
            });
          }
        },
        controller.signal,
      );
    } catch (error) {
      if (!(error instanceof DOMException && error.name === "AbortError")) {
        patchAssistant(aid, (message) => {
          message.status = "failed";
          message.error = error instanceof Error ? error.message : "请求失败";
        });
      }
    } finally {
      setStreaming(false);
      controllerRef.current = null;
      refreshSessions();
    }
  };

  const stop = async () => {
    const runId = runIdRef.current;
    if (runId) await chatApi.stop(runId).catch(() => undefined);
    controllerRef.current?.abort();
    setMessages((prev) =>
      prev.map((item) =>
        item.kind === "assistant" && item.status === "streaming"
          ? { ...item, status: "stopped" as const }
          : item,
      ),
    );
    setStreaming(false);
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      send();
    }
  };

  const sessionList = (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between px-3 py-2.5">
        <span className="text-xs font-medium text-fg-faint">会话</span>
        <button
          onClick={newSession}
          disabled={streaming}
          className="rounded-md px-2 py-1 text-xs font-medium text-accent hover:bg-accent-soft disabled:opacity-40"
        >
          + 新会话
        </button>
      </div>
      <div className="min-h-0 flex-1 space-y-0.5 overflow-y-auto px-2 pb-3">
        {sessionsLoading && <Spinner label="加载会话…" />}
        {!sessionsLoading && sessions.length === 0 && (
          <div className="px-2 py-6 text-center text-xs text-fg-faint">暂无会话</div>
        )}
        {sessions.map((session) => (
          <button
            key={session.id}
            onClick={() => openSession(session.id)}
            className={`group flex w-full items-center gap-1 rounded-lg px-2.5 py-2 text-left text-xs transition-colors ${
              session.id === activeId
                ? "bg-accent-soft text-accent-fg"
                : "text-fg-muted hover:bg-surface-muted"
            }`}
          >
            <span className="min-w-0 flex-1 truncate">{session.title}</span>
            <span className="shrink-0 text-[10px] text-fg-ghost group-hover:hidden">
              {session.messageCount}
            </span>
            <span
              role="button"
              tabIndex={0}
              onClick={(event) => deleteSession(session.id, event)}
              onKeyDown={(event) => {
                if (event.key === "Enter") deleteSession(session.id, event as unknown as React.MouseEvent);
              }}
              className="hidden shrink-0 rounded p-0.5 text-fg-faint hover:text-rose-500 dark:text-rose-400 group-hover:block"
              title="删除会话"
            >
              ×
            </span>
          </button>
        ))}
      </div>
    </div>
  );

  return (
    <div className="flex gap-4 lg:h-[calc(100vh-7.5rem)]">
      <aside className="card hidden w-60 shrink-0 flex-col overflow-hidden md:flex">
        {sessionList}
      </aside>
      <section className="card flex min-h-[70vh] flex-1 flex-col overflow-hidden">
        <div className="flex items-center justify-between border-b border-line-subtle px-4 py-2.5">
          <div className="flex items-baseline gap-2">
            <h1 className="text-sm font-semibold text-fg">AI 助手</h1>
            <span className="text-[11px] text-fg-faint">
              基于客户数据与知识库回答，数字均可复算
            </span>
          </div>
          {streaming && (
            <span className="flex items-center gap-1.5 text-[11px] text-accent">
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />
              生成中
            </span>
          )}
        </div>

        <div className="flex-1 overflow-y-auto px-4 py-4 md:px-6">
          {loadingSession && <Spinner label="加载会话…" />}
          {!loadingSession && messages.length === 0 && (
            <div className="flex h-full flex-col items-center justify-center gap-4 py-12">
              <EmptyState
                title="问点什么？"
                hint="我可以查询客户 AI 用量、分析趋势与风险、检索客户全景文档、生成报告草稿（报告需审批后发送）。"
              />
              <div className="grid w-full max-w-lg grid-cols-1 gap-2 sm:grid-cols-2">
                {suggestions.map((item) => (
                  <button
                    key={item}
                    onClick={() => send(item)}
                    className="rounded-lg border border-line bg-surface px-3 py-2.5 text-left text-xs text-fg-muted transition hover:border-accent-line hover:bg-accent-soft hover:text-accent-fg"
                  >
                    {item}
                  </button>
                ))}
              </div>
            </div>
          )}
          <div className="space-y-6">
            {messages.map((message) =>
              message.kind === "user" ? (
                <div key={message.id} className="flex justify-end">
                  <div className="max-w-[85%] rounded-2xl rounded-br-md bg-indigo-600 px-3.5 py-2.5 text-[13.5px] leading-relaxed text-white">
                    {message.text}
                  </div>
                </div>
              ) : (
                <AssistantBubble key={message.id} message={message} />
              ),
            )}
          </div>
          <div ref={bottomRef} />
        </div>

        <div className="border-t border-line-subtle p-3">
          <div className="flex items-end gap-2">
            <textarea
              ref={textareaRef}
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={onKeyDown}
              rows={2}
              placeholder="输入问题，Enter 发送，Shift+Enter 换行"
              className="max-h-40 min-h-[44px] flex-1 resize-none rounded-xl border border-line px-3 py-2.5 text-sm text-fg outline-none transition focus:border-accent-line-strong focus:ring-2 focus:ring-accent-ring"
            />
            {streaming ? (
              <button
                onClick={stop}
                className="btn h-[44px] border border-line bg-surface text-fg-muted hover:bg-surface-muted"
              >
                停止
              </button>
            ) : (
              <button
                onClick={() => send()}
                disabled={!input.trim()}
                className="btn-primary h-[44px]"
              >
                发送
              </button>
            )}
          </div>
          <div className="mt-1.5 flex justify-between text-[10.5px] text-fg-faint">
            <span>数字来自平台数据，口径以回答中的「数据截止日期」为准；预测为估计值。</span>
            <span>报告类内容需经理/管理员审批后发送</span>
          </div>
        </div>
      </section>
    </div>
  );
}
