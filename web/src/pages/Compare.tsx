import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type { CompareResponse, CustomerListItem, Range } from "../api/types";
import EChart from "../components/EChart";
import { EmptyState, PageHeader, Spinner } from "../components/ui";
import {
  downloadCsv,
  fmtCompact,
  fmtDate,
  fmtNumber,
} from "../lib/format";

const PALETTE = ["#4f46e5", "#0ea5e9", "#10b981", "#f59e0b", "#ec4899"];
const MAX_COMPARE = 5;

export default function ComparePage() {
  const [params, setParams] = useSearchParams();
  const namesParam = params.get("names") ?? "";
  const names = useMemo(
    () => Array.from(new Set(namesParam.split(",").filter(Boolean))).slice(0, MAX_COMPARE),
    [namesParam],
  );

  const [customers, setCustomers] = useState<CustomerListItem[]>([]);
  const [query, setQuery] = useState("");
  const [data, setData] = useState<CompareResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [range] = useState<Range>({});

  useEffect(() => {
    api
      .customers()
      .then((res) => setCustomers(res.customers))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    if (names.length === 0) {
      setData(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError("");
    api
      .compare(names, range)
      .then((res) => {
        if (cancelled) return;
        setData(res);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "加载失败");
        setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [namesParam, range.from, range.to]);

  const toggle = (name: string) => {
    setParams(
      (prev) => {
        const current = (prev.get("names") ?? "").split(",").filter(Boolean);
        const next = current.includes(name)
          ? current.filter((item) => item !== name)
          : current.length >= MAX_COMPARE
            ? current
            : [...current, name];
        const params = new URLSearchParams(prev);
        if (next.length) params.set("names", next.join(","));
        else params.delete("names");
        return params;
      },
      { replace: true },
    );
  };

  const options = useMemo(() => {
    if (!data || data.customers.length === 0) return null;
    const dates = Array.from(
      new Set(data.customers.flatMap((customer) => customer.dates)),
    ).sort();
    return {
      color: PALETTE,
      tooltip: {
        trigger: "axis",
        valueFormatter: (value: unknown) => fmtNumber(value as number),
        backgroundColor: "rgba(255,255,255,0.96)",
        borderColor: "#e2e8f0",
        textStyle: { color: "#334155", fontSize: 12 },
        extraCssText: "box-shadow:0 4px 16px rgba(15,23,42,.08);border-radius:8px;",
      },
      legend: {
        bottom: 0,
        icon: "circle",
        itemWidth: 8,
        itemHeight: 8,
        textStyle: { fontSize: 11, color: "#64748b" },
      },
      grid: { left: 8, right: 16, top: 16, bottom: 34, containLabel: true },
      xAxis: {
        type: "category",
        boundaryGap: false,
        data: dates,
        axisLine: { lineStyle: { color: "#e2e8f0" } },
        axisTick: { show: false },
        axisLabel: {
          color: "#94a3b8",
          fontSize: 11,
          hideOverlap: true,
          interval: Math.max(0, Math.ceil(dates.length / 8) - 1),
          formatter: (value: string) => value.slice(5),
        },
      },
      yAxis: {
        type: "value",
        splitLine: { lineStyle: { color: "#f1f5f9" } },
        axisLabel: {
          color: "#94a3b8",
          fontSize: 11,
          formatter: (value: number) => fmtCompact(value),
        },
      },
      dataZoom: [{ type: "inside", throttle: 60 }],
      series: data.customers.map((customer) => {
        const index = new Map(customer.dates.map((date, i) => [date, customer.daily[i]]));
        return {
          name: customer.name,
          type: "line",
          smooth: true,
          symbol: "none",
          lineStyle: { width: 2 },
          emphasis: { focus: "series" },
          data: dates.map((date) => index.get(date) ?? null),
        };
      }),
    };
  }, [data]);

  const exportCsv = () => {
    if (!data) return;
    const rows: (string | number | null)[][] = [["客户", "日期", "用量"]];
    for (const customer of data.customers) {
      customer.dates.forEach((date, index) => {
        rows.push([customer.name, date, customer.daily[index]]);
      });
    }
    downloadCsv(`客户对比-${fmtDate(data.dataMaxDate)}.csv`, rows);
  };

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return customers
      .filter(
        (customer) =>
          !q ||
          customer.name.toLowerCase().includes(q) ||
          customer.aliases.some((alias) => alias.toLowerCase().includes(q)),
      )
      .slice(0, 80);
  }, [customers, query]);

  return (
    <div className="space-y-5">
      <PageHeader
        title="客户对比"
        subtitle={`最多 ${MAX_COMPARE} 家 · 按日总用量对比`}
        actions={
          <button className="btn-ghost" onClick={exportCsv} disabled={!data}>
            导出 CSV
          </button>
        }
      />

      <div className="grid gap-4 lg:grid-cols-[300px,1fr]">
        <div className="card flex h-fit flex-col p-3">
          <input
            className="input w-full py-1.5 text-xs"
            placeholder="搜索客户名或别名…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <div className="mt-2 max-h-[460px] overflow-y-auto">
            {filtered.map((customer) => {
              const checked = names.includes(customer.name);
              const disabled = !checked && names.length >= MAX_COMPARE;
              return (
                <label
                  key={customer.name}
                  className={`flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm ${
                    disabled ? "cursor-not-allowed opacity-40" : "hover:bg-slate-50"
                  }`}
                >
                  <input
                    type="checkbox"
                    className="accent-indigo-600"
                    checked={checked}
                    disabled={disabled}
                    onChange={() => toggle(customer.name)}
                  />
                  <span className="truncate text-slate-700">{customer.name}</span>
                </label>
              );
            })}
            {filtered.length === 0 && (
              <div className="px-2 py-6 text-center text-xs text-slate-400">
                没有匹配的客户
              </div>
            )}
          </div>
        </div>

        <div className="space-y-4">
          {names.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {names.map((name, index) => (
                <span
                  key={name}
                  className="inline-flex items-center gap-1.5 rounded-md bg-white px-2 py-1 text-xs text-slate-600 ring-1 ring-slate-200"
                >
                  <span
                    className="h-2 w-2 rounded-full"
                    style={{ backgroundColor: PALETTE[index % PALETTE.length] }}
                  />
                  {name}
                  <button
                    className="text-slate-300 hover:text-slate-600"
                    onClick={() => toggle(name)}
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>
          )}

          {names.length === 0 ? (
            <div className="card">
              <EmptyState
                title="选择客户开始对比"
                hint="在左侧勾选 2–5 家客户，对比它们的日消耗走势与关键指标。"
              />
            </div>
          ) : error ? (
            <div className="card p-4 text-sm text-rose-600">{error}</div>
          ) : loading && !data ? (
            <div className="card">
              <Spinner />
            </div>
          ) : (
            <>
              <div className="card p-4">
                <div className="mb-1 flex items-baseline justify-between">
                  <h2 className="text-sm font-semibold text-slate-800">日用量走势</h2>
                  <span className="text-[11px] text-slate-400">
                    数据截止 {fmtDate(data?.dataMaxDate)}
                  </span>
                </div>
                {options ? (
                  <EChart option={options} height={360} className="w-full" />
                ) : (
                  <EmptyState title="暂无数据" />
                )}
              </div>

              <div className="card overflow-hidden">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-slate-100 text-left text-[11px] uppercase tracking-wide text-slate-400">
                      <th className="px-4 py-2.5 font-medium">客户</th>
                      <th className="px-4 py-2.5 font-medium">总消耗</th>
                      <th className="px-4 py-2.5 font-medium">日均消耗</th>
                      <th className="px-4 py-2.5 font-medium">覆盖天数</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data?.customers.map((customer, index) => (
                      <tr
                        key={customer.name}
                        className="border-b border-slate-50 last:border-0"
                      >
                        <td className="px-4 py-2.5">
                          <span className="inline-flex items-center gap-2">
                            <span
                              className="h-2 w-2 rounded-full"
                              style={{ backgroundColor: PALETTE[index % PALETTE.length] }}
                            />
                            <span className="text-slate-700">{customer.name}</span>
                          </span>
                        </td>
                        <td className="px-4 py-2.5 tabular-nums text-slate-700">
                          {fmtNumber(customer.kpi.totalAll)}
                        </td>
                        <td className="px-4 py-2.5 tabular-nums text-slate-700">
                          {fmtNumber(customer.kpi.avgDaily)}
                        </td>
                        <td className="px-4 py-2.5 tabular-nums text-slate-500">
                          {customer.kpi.days} 天
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
