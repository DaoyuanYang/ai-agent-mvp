import { useEffect, useState } from "react";
import { opsApi } from "../api/ops";
import type { OpsCosts, OpsQuality, OpsSummary } from "../api/ops";
import { useAuth } from "../auth";
import EChart from "../components/EChart";
import { EmptyState, PageHeader, Segmented, Spinner } from "../components/ui";
import { fmtCompact, fmtNumber } from "../lib/format";

const METRIC_LABEL: Record<string, string> = {
  recallAt10: "Recall@10",
  recall_at_10: "Recall@10",
  "recall@10": "Recall@10",
  "recall@5": "Recall@5",
  mrr: "MRR",
  faithfulness: "Faithfulness",
  answerRate: "有答案率",
  cases: "题目数",
};

function Kpi({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="card px-4 py-3">
      <div className="text-[11px] text-slate-400">{label}</div>
      <div className="mt-1 text-xl font-semibold tracking-tight text-slate-900">{value}</div>
      {hint && <div className="mt-0.5 text-[10.5px] text-slate-400">{hint}</div>}
    </div>
  );
}

function pct(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined) return "—";
  return `${(value * 100).toFixed(digits)}%`;
}

export default function OpsPage() {
  const { me } = useAuth();
  const [days, setDays] = useState(30);
  const [summary, setSummary] = useState<OpsSummary | null>(null);
  const [quality, setQuality] = useState<OpsQuality | null>(null);
  const [costs, setCosts] = useState<OpsCosts | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const allowed = me?.user.role === "admin" || me?.user.role === "manager";

  useEffect(() => {
    if (!allowed) return;
    let cancelled = false;
    setLoading(true);
    setError("");
    Promise.all([opsApi.summary(days), opsApi.quality(days), opsApi.costs(days)])
      .then(([summaryData, qualityData, costsData]) => {
        if (cancelled) return;
        setSummary(summaryData);
        setQuality(qualityData);
        setCosts(costsData);
      })
      .catch((err) => !cancelled && setError(err instanceof Error ? err.message : "加载失败"))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [days, allowed]);

  if (!allowed) {
    return (
      <div className="card">
        <EmptyState title="需要经理或管理员权限" hint="运营指标对普通成员不可见。" />
      </div>
    );
  }

  const costOption =
    costs && costs.daily.length > 0
      ? {
          tooltip: { trigger: "axis" as const },
          grid: { left: 56, right: 16, top: 20, bottom: 28 },
          xAxis: { type: "category" as const, data: costs.daily.map((row) => row.day.slice(5)) },
          yAxis: { type: "value" as const, name: "元" },
          series: [
            {
              name: "成本",
              type: "line" as const,
              smooth: true,
              showSymbol: false,
              areaStyle: { opacity: 0.12 },
              data: costs.daily.map((row) => row.costCny),
            },
          ],
        }
      : null;

  return (
    <div className="space-y-4">
      <PageHeader
        title="运营指标"
        subtitle="运行量 / 成功率 / 延迟 / 成本 / 质量信号（准确率分口径展示，不合并成一个数）"
        actions={
          <Segmented
            value={days}
            options={[
              { value: 7, label: "7 天" },
              { value: 30, label: "30 天" },
              { value: 90, label: "90 天" },
            ]}
            onChange={setDays}
          />
        }
      />

      {loading && <Spinner label="加载指标…" />}
      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
          {error}
        </div>
      )}

      {summary && (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
          <Kpi label={`运行数（${summary.windowDays} 天）`} value={fmtNumber(summary.runs)} />
          <Kpi
            label="成功率"
            value={pct(summary.successRate)}
            hint={
              Object.entries(summary.statuses)
                .map(([key, value]) => `${key}:${value}`)
                .join(" · ") || "暂无运行"
            }
          />
          <Kpi
            label="延迟 p50 / p95"
            value={`${summary.latencyMs.p50 !== null ? Math.round(summary.latencyMs.p50 / 100) / 10 : "—"}s / ${
              summary.latencyMs.p95 !== null ? Math.round(summary.latencyMs.p95 / 100) / 10 : "—"
            }s`}
          />
          <Kpi
            label="Tokens"
            value={fmtCompact(summary.tokens.prompt + summary.tokens.completion)}
            hint={`输入 ${fmtCompact(summary.tokens.prompt)} · 输出 ${fmtCompact(summary.tokens.completion)}`}
          />
          <Kpi label="成本" value={`¥${summary.costCny.toFixed(2)}`} hint="按模型价目表估算" />
          <Kpi label="待审批" value={fmtNumber(summary.pendingApprovals)} hint="当前积压" />
        </div>
      )}

      <div className="grid gap-4 xl:grid-cols-2">
        {quality && (
          <div className="card p-4">
            <h2 className="text-sm font-semibold text-slate-900">质量信号（{quality.windowDays} 天）</h2>
            <div className="mt-3 grid grid-cols-3 gap-3 text-center">
              <div className="rounded-lg bg-slate-50 py-2.5">
                <div className="text-lg font-semibold text-slate-900">
                  {pct(quality.feedback.likeRate)}
                </div>
                <div className="text-[10.5px] text-slate-400">
                  点赞率（👍{quality.feedback.up} / 👎{quality.feedback.down}）
                </div>
              </div>
              <div className="rounded-lg bg-slate-50 py-2.5">
                <div className="text-lg font-semibold text-slate-900">
                  {pct(quality.approvals.passRate)}
                </div>
                <div className="text-[10.5px] text-slate-400">
                  审批通过率（{fmtNumber(Number(quality.approvals.approved ?? 0))} 通过 /{" "}
                  {fmtNumber(Number(quality.approvals.rejected ?? 0))} 拒绝）
                </div>
              </div>
              <div className="rounded-lg bg-slate-50 py-2.5">
                <div className="text-lg font-semibold text-slate-900">
                  {fmtNumber(quality.knowledge.documents)}
                </div>
                <div className="text-[10.5px] text-slate-400">
                  知识文档 · {fmtNumber(quality.knowledge.chunks)} 块（已向量化{" "}
                  {fmtNumber(quality.knowledge.embedded)}）
                </div>
              </div>
            </div>

            <div className="mt-4">
              <div className="text-[11px] font-medium text-slate-500">
                最近评测
                {quality.eval.finishedAt
                  ? ` · ${quality.eval.finishedAt.slice(0, 16).replace("T", " ")}`
                  : " · 尚未运行"}
              </div>
              {quality.eval.metrics ? (
                <div className="mt-1.5 flex flex-wrap gap-2">
                  {Object.entries(
                    ((quality.eval.metrics.overall as Record<string, unknown> | undefined) ??
                      quality.eval.metrics) as Record<string, unknown>,
                  )
                    .filter(([, value]) => typeof value === "number")
                    .map(([key, value]) => (
                      <span key={key} className="chip bg-slate-100 text-slate-600">
                        {METRIC_LABEL[key] ?? key}：{Number(value).toFixed(4)}
                      </span>
                    ))}
                </div>
              ) : (
                <div className="mt-1 text-[11px] text-slate-400">
                  运行 `uv run python scripts/eval_rag.py` 生成基线。
                </div>
              )}
              {quality.eval.categories.length > 0 && (
                <table className="mt-3 w-full text-left text-[11.5px]">
                  <thead className="text-[10.5px] uppercase tracking-wide text-slate-400">
                    <tr>
                      <th className="py-1 font-medium">类别</th>
                      <th className="py-1 text-right font-medium">题目</th>
                      <th className="py-1 text-right font-medium">Recall@10</th>
                      <th className="py-1 text-right font-medium">MRR</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-50">
                    {quality.eval.categories.map((row) => (
                      <tr key={row.category}>
                        <td className="py-1.5 text-slate-600">{row.category}</td>
                        <td className="py-1.5 text-right text-slate-500">{row.cases}</td>
                        <td className="py-1.5 text-right text-slate-500">
                          {row.recall10 !== null ? row.recall10.toFixed(3) : "—"}
                        </td>
                        <td className="py-1.5 text-right text-slate-500">
                          {row.mrr !== null ? row.mrr.toFixed(3) : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        )}

        <div className="card p-4">
          <h2 className="text-sm font-semibold text-slate-900">每日成本</h2>
          {costOption ? (
            <EChart option={costOption} height={220} />
          ) : (
            <div className="py-12 text-center text-xs text-slate-400">窗口内暂无运行</div>
          )}
        </div>
      </div>

      {costs && (
        <div className="grid gap-4 xl:grid-cols-2">
          <div className="card p-4">
            <h2 className="mb-2 text-sm font-semibold text-slate-900">按意图</h2>
            <table className="w-full text-left text-[12px]">
              <thead className="text-[10.5px] uppercase tracking-wide text-slate-400">
                <tr>
                  <th className="py-1 font-medium">意图</th>
                  <th className="py-1 text-right font-medium">运行</th>
                  <th className="py-1 text-right font-medium">成本</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-50">
                {costs.byRoute.map((row) => (
                  <tr key={row.route}>
                    <td className="py-1.5 text-slate-600">{row.route}</td>
                    <td className="py-1.5 text-right text-slate-500">{fmtNumber(row.runs)}</td>
                    <td className="py-1.5 text-right text-slate-500">¥{row.costCny.toFixed(2)}</td>
                  </tr>
                ))}
                {costs.byRoute.length === 0 && (
                  <tr>
                    <td colSpan={3} className="py-6 text-center text-slate-400">
                      暂无数据
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          <div className="card p-4">
            <h2 className="mb-2 text-sm font-semibold text-slate-900">按用户（Top 20）</h2>
            <table className="w-full text-left text-[12px]">
              <thead className="text-[10.5px] uppercase tracking-wide text-slate-400">
                <tr>
                  <th className="py-1 font-medium">用户</th>
                  <th className="py-1 text-right font-medium">运行</th>
                  <th className="py-1 text-right font-medium">成本</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-50">
                {costs.byUser.map((row) => (
                  <tr key={row.user}>
                    <td className="py-1.5 text-slate-600">{row.user}</td>
                    <td className="py-1.5 text-right text-slate-500">{fmtNumber(row.runs)}</td>
                    <td className="py-1.5 text-right text-slate-500">¥{row.costCny.toFixed(2)}</td>
                  </tr>
                ))}
                {costs.byUser.length === 0 && (
                  <tr>
                    <td colSpan={3} className="py-6 text-center text-slate-400">
                      暂无数据
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
