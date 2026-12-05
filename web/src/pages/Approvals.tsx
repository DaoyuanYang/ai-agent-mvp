import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { approvalsApi } from "../api/approvals";
import type { Approval } from "../api/approvals";
import { useAuth } from "../auth";
import { EmptyState, PageHeader, Segmented, Spinner } from "../components/ui";
import { fmtDate } from "../lib/format";

const STATUS_STYLE: Record<string, { label: string; chip: string }> = {
  pending: { label: "待审批", chip: "chip-warning" },
  approved: { label: "已通过", chip: "chip-success" },
  rejected: { label: "已拒绝", chip: "chip-danger" },
  expired: { label: "已过期", chip: "chip-neutral" },
};

const SEND_LABEL: Record<string, string> = {
  sent: "飞书通知已发送",
  disabled: "飞书通知未配置（未外发）",
  failed: "飞书通知发送失败",
  skipped: "未发送",
};

export default function ApprovalsPage() {
  const { me } = useAuth();
  const [params, setParams] = useSearchParams();
  const [status, setStatus] = useState<"pending" | "all">("pending");
  const [items, setItems] = useState<Approval[]>([]);
  const [loading, setLoading] = useState(true);
  const [selectedId, setSelectedId] = useState<string | null>(params.get("id"));
  const [comment, setComment] = useState("");
  const [deciding, setDeciding] = useState(false);
  const [sendStatus, setSendStatus] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const canDecide = me?.user.role === "admin" || me?.user.role === "manager";

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await approvalsApi.list(status === "pending" ? "pending" : undefined, 100);
      setItems(res.approvals);
    } catch {
      setItems([]);
    } finally {
      setLoading(false);
    }
  }, [status]);

  useEffect(() => {
    load();
  }, [load]);

  const selected = useMemo(
    () => items.find((item) => item.approvalId === selectedId) ?? null,
    [items, selectedId],
  );

  const select = (approval: Approval) => {
    setSelectedId(approval.approvalId);
    setParams({ id: approval.approvalId }, { replace: true });
    setComment("");
    setSendStatus(null);
    setNotice("");
    setError("");
  };

  const decide = async (decision: "approved" | "rejected") => {
    if (!selected || deciding) return;
    setDeciding(true);
    setError("");
    try {
      const result = await approvalsApi.decide(selected.approvalId, decision, comment.trim() || undefined);
      setItems((prev) =>
        prev.map((item) => (item.approvalId === result.approvalId ? { ...item, ...result } : item)),
      );
      setSendStatus(result.sendStatus ?? null);
      setNotice(
        `${result.title ?? "报告草稿"} ${
          result.status === "approved" ? "已通过" : "已拒绝"
        }${result.sendStatus ? ` · ${SEND_LABEL[result.sendStatus] ?? result.sendStatus}` : ""}`,
      );
      if (status === "pending") {
        setItems((prev) => prev.filter((item) => item.approvalId !== result.approvalId));
        setSelectedId(null);
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : "操作失败";
      setError(
        message === "cannot_decide_own_request"
          ? "不能审批自己发起的申请，请由其他经理或管理员处理。"
          : message === "approval_not_pending"
            ? "该审批已被处理。"
            : message === "approval_expired"
              ? "该审批已过期，请重新发起报告生成。"
              : message,
      );
    } finally {
      setDeciding(false);
    }
  };

  const pendingCount = items.filter((item) => item.status === "pending").length;

  return (
    <div className="space-y-4">
      <PageHeader
        title="审批"
        subtitle={
          canDecide
            ? `报告草稿对外发送前需审批 · 当前待处理 ${pendingCount} 条`
            : "报告草稿需经理/管理员审批后发送；这里可查看自己发起的申请"
        }
        actions={
          <Segmented
            value={status}
            options={[
              { value: "pending", label: "待审批" },
              { value: "all", label: "全部" },
            ]}
            onChange={(value) => setStatus(value)}
          />
        }
      />

      {notice && (
        <div className="alert-success px-3 py-2 text-xs">
          {notice}
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-[340px_1fr]">
        <div className="card max-h-[70vh] overflow-y-auto">
          {loading && <Spinner label="加载审批…" />}
          {!loading && items.length === 0 && (
            <EmptyState
              title={status === "pending" ? "没有待审批项" : "暂无审批记录"}
              hint="在 AI 助手里生成报告草稿后，会在这里等待审批。"
            />
          )}
          <div className="divide-y divide-line-subtle">
            {items.map((item) => (
              <button
                key={item.approvalId}
                onClick={() => select(item)}
                className={`w-full px-3.5 py-3 text-left transition-colors ${
                  item.approvalId === selectedId ? "bg-accent-soft" : "hover:bg-surface-muted"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-xs font-medium text-fg">
                    {item.title ?? "报告草稿"}
                  </span>
                  <span
                    className={`shrink-0 rounded-full px-1.5 py-0.5 text-[10px] ${
                      STATUS_STYLE[item.status]?.chip ?? "bg-surface-sunken text-fg-subtle"
                    }`}
                  >
                    {STATUS_STYLE[item.status]?.label ?? item.status}
                  </span>
                </div>
                <div className="mt-1 flex items-center gap-2 text-[10.5px] text-fg-faint">
                  <span>{fmtDate(item.expiresAt)} 过期</span>
                  <span>·</span>
                  <span className="truncate">{item.draft?.slice(0, 40) ?? ""}</span>
                </div>
              </button>
            ))}
          </div>
        </div>

        <div className="card min-h-[40vh] p-4 md:p-5">
          {!selected && (
            <EmptyState title="选择一条审批查看详情" hint="左侧列表点击后在右侧预览报告草稿并处理。" />
          )}
          {selected && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <h2 className="text-sm font-semibold text-fg">
                    {selected.title ?? "报告草稿"}
                  </h2>
                  <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-fg-faint">
                    <span
                      className={`rounded-full px-1.5 py-0.5 ${
                        STATUS_STYLE[selected.status]?.chip ?? "bg-surface-sunken text-fg-subtle"
                      }`}
                    >
                      {STATUS_STYLE[selected.status]?.label ?? selected.status}
                    </span>
                    <span>类型：{selected.type === "report_send" ? "报告发送" : selected.type}</span>
                    <span>·</span>
                    <span>有效期至 {fmtDate(selected.expiresAt)}</span>
                    {selected.runId && <span>· run {selected.runId.slice(0, 8)}</span>}
                  </div>
                </div>
              </div>

              <div className="max-h-[46vh] overflow-y-auto whitespace-pre-wrap rounded-lg border border-line-subtle bg-surface-muted p-3.5 text-[13px] leading-relaxed text-fg-muted">
                {selected.draft ?? "（无草稿内容）"}
              </div>

              {selected.citations.length > 0 && (
                <div>
                  <div className="mb-1 text-[11px] font-medium text-fg-subtle">
                    引用 {selected.citations.length} 条
                  </div>
                  <ol className="space-y-1">
                    {selected.citations.map((citation, index) => (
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
                          citation.title
                        )}
                        {citation.section && (
                          <span className="text-fg-faint"> · {citation.section}</span>
                        )}
                      </li>
                    ))}
                  </ol>
                </div>
              )}

              {selected.status === "pending" && canDecide && (
                <div className="space-y-2 border-t border-line-subtle pt-3">
                  <textarea
                    value={comment}
                    onChange={(event) => setComment(event.target.value)}
                    rows={2}
                    placeholder="审批意见（可选，拒绝时建议填写）"
                    className="w-full resize-none rounded-lg border border-line px-3 py-2 text-xs outline-none focus:border-accent-line-strong focus:ring-2 focus:ring-accent-ring"
                  />
                  <div className="flex gap-2">
                    <button
                      onClick={() => decide("approved")}
                      disabled={deciding}
                      className="btn-primary"
                    >
                      {deciding ? "处理中…" : "通过并发送"}
                    </button>
                    <button
                      onClick={() => decide("rejected")}
                      disabled={deciding}
                      className="btn-danger"
                    >
                      拒绝
                    </button>
                  </div>
                </div>
              )}

              {selected.status !== "pending" && (
                <div className="border-t border-line-subtle pt-3 text-[11.5px] text-fg-subtle">
                  处理结果：{STATUS_STYLE[selected.status]?.label ?? selected.status}
                  {selected.decidedAt && ` · ${selected.decidedAt.slice(0, 16).replace("T", " ")}`}
                  {selected.comment && ` · 意见：${selected.comment}`}
                  {sendStatus && ` · ${SEND_LABEL[sendStatus] ?? sendStatus}`}
                </div>
              )}
              {error && (
                <div className="alert-danger px-3 py-2 text-xs">
                  {error}
                </div>
              )}
              {selected.status === "pending" && !canDecide && (
                <div className="text-[11.5px] text-fg-faint">
                  仅经理/管理员可处理审批。
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
