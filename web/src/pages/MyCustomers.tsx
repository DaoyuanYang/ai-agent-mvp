import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { MyCustomer } from "../api/types";
import { EmptyState, PageHeader, Spinner } from "../components/ui";
import {
  fmtDate,
  fmtPercent,
  fmtRatio,
  SEVERITY_STYLE,
} from "../lib/format";

export default function MyCustomersPage() {
  const [rows, setRows] = useState<MyCustomer[] | null>(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [onlyRisk, setOnlyRisk] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api
      .myCustomers()
      .then((data) => !cancelled && setRows(data))
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "加载失败");
          setRows([]);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const filtered = useMemo(() => {
    if (!rows) return [];
    const q = query.trim().toLowerCase();
    return rows
      .filter((row) => !q || row.customerName.toLowerCase().includes(q))
      .filter(
        (row) =>
          !onlyRisk ||
          row.quotaSummary?.severity === "destructive" ||
          row.quotaSummary?.severity === "warning",
      )
      .sort((a, b) => {
        const rank = (row: MyCustomer) => {
          switch (row.quotaSummary?.severity) {
            case "destructive":
              return 0;
            case "warning":
              return 1;
            case "info":
              return 2;
            case "success":
              return 3;
            default:
              return 4;
          }
        };
        return rank(a) - rank(b) || a.customerName.localeCompare(b.customerName, "zh-CN");
    });
  }, [rows, query, onlyRisk]);

  const riskCount =
    rows?.filter(
      (row) =>
        row.quotaSummary?.severity === "destructive" ||
        row.quotaSummary?.severity === "warning",
    ).length ?? 0;

  return (
    <div className="space-y-5">
      <PageHeader
        title="我的客户"
        subtitle={
          rows
            ? `共 ${rows.length} 家 · 额度风险 ${riskCount} 家`
            : "按 FDE / FDE-B角 / CSM / RM 归属统计"
        }
        actions={
          <>
            <input
              className="input w-52 py-1.5 text-xs"
              placeholder="搜索客户名…"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
            <label className="flex cursor-pointer items-center gap-1.5 text-xs text-fg-subtle">
              <input
                type="checkbox"
                className="accent-indigo-600"
                checked={onlyRisk}
                onChange={(event) => setOnlyRisk(event.target.checked)}
              />
              只看风险客户
            </label>
          </>
        }
      />

      {error && <div className="card p-4 text-sm text-rose-600 dark:text-rose-400">{error}</div>}

      {rows === null ? (
        <Spinner />
      ) : rows.length === 0 ? (
        <div className="card">
          <EmptyState
            title="名下暂无客户归属"
            hint="如果应该看到客户，请联系管理员同步 customer_assignments；管理员与经理可在运营看板查看全量客户。"
            action={
              <Link to="/" className="btn-primary">
                去运营看板
              </Link>
            }
          />
        </div>
      ) : (
        <div className="card overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-line-subtle text-left text-[11px] uppercase tracking-wide text-fg-faint">
                  <th className="px-4 py-2.5 font-medium">客户</th>
                  <th className="px-4 py-2.5 font-medium">我的角色</th>
                  <th className="px-4 py-2.5 font-medium">额度状态</th>
                  <th className="px-4 py-2.5 font-medium">预测消耗</th>
                  <th className="px-4 py-2.5 font-medium">消耗速率</th>
                  <th className="px-4 py-2.5 font-medium">同步时间</th>
                  <th className="px-4 py-2.5" />
                </tr>
              </thead>
              <tbody>
                {filtered.map((row) => {
                  const quota = row.quotaSummary;
                  const style = quota?.severity
                    ? SEVERITY_STYLE[quota.severity]
                    : null;
                  return (
                    <tr
                      key={`${row.customerId}-${row.customerName}`}
                      className="border-b border-line-subtle last:border-0 hover:bg-surface-muted/60"
                    >
                      <td className="px-4 py-3">
                        <div className="font-medium text-fg">
                          {row.customerName}
                        </div>
                        {row.industries?.l1 && (
                          <div className="mt-0.5 text-[11px] text-fg-faint">
                            {row.industries.l1}
                            {row.industries.l2 ? ` / ${row.industries.l2}` : ""}
                          </div>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap gap-1">
                          {row.myRoles.length === 0 ? (
                            <span className="text-xs text-fg-ghost">—</span>
                          ) : (
                            row.myRoles.map((role) => (
                              <span
                                key={role}
                                className="chip bg-accent-soft text-accent-fg"
                              >
                                {role}
                              </span>
                            ))
                          )}
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        {style ? (
                          <span className={`chip ${style.chip}`}>{style.label}</span>
                        ) : (
                          <span className="text-xs text-fg-ghost">无额度快照</span>
                        )}
                      </td>
                      <td className="px-4 py-3 tabular-nums text-fg-muted">
                        {quota?.forecastProgress !== null && quota?.forecastProgress !== undefined
                          ? fmtPercent(quota.forecastProgress)
                          : "—"}
                      </td>
                      <td className="px-4 py-3 tabular-nums text-fg-muted">
                        {quota?.burnRate !== null && quota?.burnRate !== undefined
                          ? fmtRatio(quota.burnRate)
                          : "—"}
                      </td>
                      <td className="px-4 py-3 text-xs text-fg-faint">
                        {fmtDate(row.syncedAt)}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <Link
                          to={`/?customer=${encodeURIComponent(row.customerName)}`}
                          className="text-xs font-medium text-accent hover:text-accent-fg"
                        >
                          查看 →
                        </Link>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {filtered.length === 0 && (
            <div className="py-12 text-center text-xs text-fg-faint">
              没有匹配的客户
            </div>
          )}
        </div>
      )}
    </div>
  );
}
