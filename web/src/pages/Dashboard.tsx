import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type {
  CustomerListItem,
  Dashboard,
  QuotaSummary,
  Range,
} from "../api/types";
import EChart from "../components/EChart";
import { EmptyState, PageHeader, Segmented, Spinner } from "../components/ui";
import {
  daysBetween,
  downloadCsv,
  fmtCompact,
  fmtDate,
  fmtNumber,
  fmtPercent,
  fmtRatio,
  shiftDate,
  SEVERITY_STYLE,
} from "../lib/format";

type Preset = "all" | "90" | "30" | "7" | "custom";

const PRESETS: { value: Preset; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "90", label: "近 90 天" },
  { value: "30", label: "近 30 天" },
  { value: "7", label: "近 7 天" },
  { value: "custom", label: "自定义" },
];

export default function DashboardPage() {
  const [params, setParams] = useSearchParams();
  const selected = params.get("customer") ?? "";

  const [customers, setCustomers] = useState<CustomerListItem[]>([]);
  const [data, setData] = useState<Dashboard | null>(null);
  const [quota, setQuota] = useState<QuotaSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [preset, setPreset] = useState<Preset>("all");
  const [customFrom, setCustomFrom] = useState("");
  const [customTo, setCustomTo] = useState("");

  const anchor = data?.dataMaxDate ?? null;

  useEffect(() => {
    api
      .customers()
      .then((res) => setCustomers(res.customers))
      .catch(() => undefined);
  }, []);

  const range = useMemo<Range>(() => {
    if (preset === "all") return {};
    if (preset === "custom") {
      return { from: customFrom || undefined, to: customTo || undefined };
    }
    if (!anchor) return {};
    const days = Number(preset);
    return { from: shiftDate(anchor, -(days - 1)), to: anchor };
  }, [preset, customFrom, customTo, anchor]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    const promise = selected
      ? api.customer(selected, range)
      : api.overview(range);
    promise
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
  }, [selected, range.from, range.to]);

  useEffect(() => {
    let cancelled = false;
    setQuota(null);
    if (!selected) return;
    api
      .quotaSummary(selected)
      .then((res) => !cancelled && setQuota(res.data))
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [selected]);

  const choose = (name: string) => {
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (name) next.set("customer", name);
        else next.delete("customer");
        return next;
      },
      { replace: true },
    );
  };

  const chartOption = useMemo(() => {
    if (!data) return null;
    return {
      color: data.series.map((s) => s.color),
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "line", lineStyle: { color: "#cbd5e1" } },
        valueFormatter: (value: unknown) => fmtNumber(value as number),
        backgroundColor: "rgba(255,255,255,0.96)",
        borderColor: "#e2e8f0",
        textStyle: { color: "#334155", fontSize: 12 },
        extraCssText: "box-shadow:0 4px 16px rgba(15,23,42,.08);border-radius:8px;",
      },
      legend: {
        type: "scroll",
        bottom: 0,
        icon: "circle",
        itemWidth: 8,
        itemHeight: 8,
        itemGap: 14,
        textStyle: { fontSize: 11, color: "#64748b" },
      },
      grid: { left: 8, right: 16, top: 16, bottom: 34, containLabel: true },
      xAxis: {
        type: "category",
        boundaryGap: false,
        data: data.dates,
        axisLine: { lineStyle: { color: "#e2e8f0" } },
        axisTick: { show: false },
        axisLabel: {
          color: "#94a3b8",
          fontSize: 11,
          hideOverlap: true,
          interval: Math.max(0, Math.ceil(data.dates.length / 8) - 1),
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
      series: data.series.map((series) => ({
        name: series.name,
        type: "line",
        stack: "total",
        symbol: "none",
        smooth: false,
        lineStyle: { width: 0 },
        areaStyle: { opacity: 0.78 },
        emphasis: { focus: "series" },
        data: series.data,
      })),
    };
  }, [data]);

  const exportCsv = () => {
    if (!data) return;
    const rows: (string | number | null)[][] = [
      ["日期", ...data.series.map((s) => s.name), "合计"],
    ];
    data.dates.forEach((date, index) => {
      const dayTotal = data.series.reduce((sum, s) => sum + s.data[index], 0);
      rows.push([date, ...data.series.map((s) => s.data[index]), dayTotal]);
    });
    rows.push(["合计", ...data.series.map((s) => s.total), data.kpi.totalAll]);
    downloadCsv(`${data.customer.name}-用量-${fmtDate(anchor)}.csv`, rows);
  };

  const title = selected || data?.customer.name || "全部客户合计";

  return (
    <div className="space-y-5">
      <PageHeader
        title="运营看板"
        subtitle={
          data
            ? `数据截止 ${fmtDate(data.dataMaxDate)} · 同步于 ${fmtDate(data.syncedAt)}`
            : "客户 AI 用量与额度"
        }
        actions={
          <>
            <CustomerPicker
              customers={customers}
              value={selected}
              onChange={choose}
            />
            <button className="btn-ghost" onClick={exportCsv} disabled={!data}>
              导出 CSV
            </button>
          </>
        }
      />

      <div className="flex flex-wrap items-center justify-between gap-2">
        <Segmented value={preset} options={PRESETS} onChange={setPreset} />
        {preset === "custom" && (
          <div className="flex items-center gap-2 text-xs text-slate-400">
            <input
              type="date"
              className="input py-1 text-xs"
              value={customFrom}
              onChange={(e) => setCustomFrom(e.target.value)}
            />
            <span>至</span>
            <input
              type="date"
              className="input py-1 text-xs"
              value={customTo}
              onChange={(e) => setCustomTo(e.target.value)}
            />
          </div>
        )}
      </div>

      {error ? (
        <div className="card p-6 text-sm text-rose-600">加载失败：{error}</div>
      ) : loading && !data ? (
        <Spinner />
      ) : !data ? (
        <div className="card">
          <EmptyState title="暂无数据" hint="请确认快照已导入，或检查数据同步任务。" />
        </div>
      ) : data.dates.length === 0 ? (
        <div className="card">
          <EmptyState
            title="所选区间暂无用量记录"
            hint="换一个时间范围，或确认该客户的数据截止日期。"
          />
        </div>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <Kpi label="总消耗" value={fmtNumber(data.kpi.totalAll)} hint="区间内合计" />
            <Kpi label="日均消耗" value={fmtNumber(data.kpi.avgDaily)} hint="按有记录天数" />
            <Kpi label="覆盖天数" value={`${data.kpi.days}`} unit="天" hint={rangeLabel(range)} />
            <Kpi
              label="峰值日"
              value={fmtCompact(data.peakDay.total)}
              hint={fmtDate(data.peakDay.date)}
            />
            <Kpi
              label="活跃产品"
              value={`${data.kpi.productCount}`}
              unit="/ 12"
              hint="区间内有消耗"
            />
          </div>

          <div className="grid gap-4 xl:grid-cols-3">
            <div className="card p-4 xl:col-span-2">
              <div className="mb-1 flex items-baseline justify-between">
                <h2 className="text-sm font-semibold text-slate-800">用量趋势</h2>
                <span className="text-[11px] text-slate-400">
                  {data.dates[0]} ~ {data.dates[data.dates.length - 1]}
                </span>
              </div>
              {chartOption && (
                <EChart option={chartOption} height={380} className="w-full" />
              )}
            </div>
            <TopProducts data={data} title={title} />
          </div>

          {selected && <QuotaPanel quota={quota} name={selected} />}
        </>
      )}
    </div>
  );
}

function rangeLabel(range: Range): string {
  if (!range.from && !range.to) return "全量区间";
  const days =
    range.from && range.to ? daysBetween(range.from, range.to) : null;
  return days ? `最近 ${days} 天` : "自定义区间";
}

function Kpi({
  label,
  value,
  unit,
  hint,
}: {
  label: string;
  value: string;
  unit?: string;
  hint?: string;
}) {
  return (
    <div className="card px-4 py-3.5">
      <div className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
        {label}
      </div>
      <div className="mt-1 text-xl font-semibold tabular-nums tracking-tight text-slate-900">
        {value}
        {unit && <span className="ml-1 text-xs font-normal text-slate-400">{unit}</span>}
      </div>
      {hint && <div className="mt-0.5 truncate text-[11px] text-slate-400">{hint}</div>}
    </div>
  );
}

function TopProducts({ data, title }: { data: Dashboard; title: string }) {
  const max = Math.max(...data.topProducts.map((p) => p.ratio), 1);
  return (
    <div className="card flex flex-col p-4">
      <div className="mb-3 flex items-baseline justify-between">
        <h2 className="text-sm font-semibold text-slate-800">产品结构</h2>
        <span className="max-w-[55%] truncate text-[11px] text-slate-400">{title}</span>
      </div>
      <div className="-mx-1 min-h-0 flex-1 space-y-2.5 overflow-y-auto px-1" style={{ maxHeight: 340 }}>
        {data.topProducts.map((product) => (
          <div key={product.name}>
            <div className="flex items-baseline justify-between gap-2 text-xs">
              <span className="truncate text-slate-600">{product.name}</span>
              <span className="shrink-0 tabular-nums text-slate-400">
                {fmtPercent(product.ratio)}
              </span>
            </div>
            <div className="mt-1 flex items-center gap-2">
              <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-100">
                <div
                  className="h-full rounded-full bg-indigo-500"
                  style={{ width: `${Math.max((product.ratio / max) * 100, product.total > 0 ? 2 : 0)}%` }}
                />
              </div>
              <span className="w-14 text-right text-[11px] tabular-nums text-slate-500">
                {fmtCompact(product.total)}
              </span>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function QuotaPanel({ quota, name }: { quota: QuotaSummary | null; name: string }) {
  if (!quota) {
    return (
      <div className="card px-4 py-3 text-xs text-slate-400">
        {name} 暂无额度快照数据。
      </div>
    );
  }
  const forecast = quota.maxForecastProgress;
  const burn = quota.maxBurnRate;
  const severity =
    forecast !== null
      ? forecast >= 100
        ? "destructive"
        : forecast >= 80
          ? "warning"
          : forecast >= 50
            ? "info"
            : "success"
      : burn !== null
        ? burn >= 1.5
          ? "destructive"
          : burn >= 1.2
            ? "warning"
            : burn >= 1.0
              ? "info"
              : "success"
        : null;
  const style = severity ? SEVERITY_STYLE[severity] : null;

  return (
    <div className="card p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h2 className="text-sm font-semibold text-slate-800">额度预警</h2>
          {style && <span className={`chip ${style.chip}`}>{style.label}</span>}
        </div>
        <span className="text-[11px] text-slate-400">
          快照 {fmtDate(quota.scrapeTime)}
          {quota.dataSource ? ` · ${quota.dataSource}` : ""}
        </span>
      </div>
      <div className="grid gap-3 md:grid-cols-2">
        <QuotaMetricBlock title="AI 通用额度" metric={quota.aiGeneral} />
        <QuotaMetricBlock title="aily 专用额度" metric={quota.ailySpecial} />
      </div>
    </div>
  );
}

function QuotaMetricBlock({
  title,
  metric,
}: {
  title: string;
  metric: QuotaSummary["aiGeneral"];
}) {
  if (!metric) {
    return (
      <div className="rounded-lg border border-slate-100 bg-slate-50/60 p-3.5">
        <div className="text-xs font-medium text-slate-500">{title}</div>
        <div className="mt-2 text-xs text-slate-400">无该额度数据</div>
      </div>
    );
  }
  const forecast = metric.forecastProgress;
  const burn = metric.forecastProgress !== null && metric.timeProgress
    ? metric.forecastProgress / metric.timeProgress
    : null;
  const severity =
    forecast === null
      ? "success"
      : forecast >= 100
        ? "destructive"
        : forecast >= 80
          ? "warning"
          : forecast >= 50
            ? "info"
            : "success";
  const style = SEVERITY_STYLE[severity];

  return (
    <div className="rounded-lg border border-slate-100 bg-slate-50/60 p-3.5">
      <div className="flex items-baseline justify-between">
        <div className="text-xs font-medium text-slate-500">{title}</div>
        <div className="text-[11px] tabular-nums text-slate-400">
          {metric.serviceStartDate ?? "—"} ~ {metric.serviceEndDate ?? "—"}
        </div>
      </div>
      <div className="mt-1.5 flex items-baseline gap-2">
        <span className="text-lg font-semibold tabular-nums text-slate-900">
          {metric.totalQuota ? fmtNumber(Number(metric.totalQuota)) : "—"}
        </span>
        <span className="text-[11px] text-slate-400">总额度</span>
        {burn !== null && (
          <span className={`ml-auto chip ${style.chip}`}>消耗速率 {fmtRatio(burn)}</span>
        )}
      </div>
      <div className="mt-3 space-y-2">
        <Progress
          label="时间进度"
          value={metric.timeProgress}
          color="bg-slate-300"
        />
        <Progress
          label="预测消耗进度"
          value={metric.forecastProgress}
          color={style.bar}
        />
      </div>
      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-400">
        <span>
          按额度可再用 <span className="tabular-nums text-slate-600">{metric.quotaRemainingDays ?? "—"}</span> 天
        </span>
        <span>
          按实际可再用 <span className="tabular-nums text-slate-600">{metric.actualRemainingDays ?? "—"}</span> 天
        </span>
      </div>
    </div>
  );
}

function Progress({
  label,
  value,
  color,
}: {
  label: string;
  value: number | null;
  color: string;
}) {
  return (
    <div>
      <div className="flex items-baseline justify-between text-[11px]">
        <span className="text-slate-400">{label}</span>
        <span className="tabular-nums text-slate-500">{fmtPercent(value)}</span>
      </div>
      <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-white">
        <div
          className={`h-full rounded-full ${color}`}
          style={{ width: `${Math.min(Math.max(value ?? 0, 0), 100)}%` }}
        />
      </div>
    </div>
  );
}

const AGGREGATE_LABEL = "📊 全部客户合计";

function CustomerPicker({
  customers,
  value,
  onChange,
}: {
  customers: CustomerListItem[];
  value: string;
  onChange: (name: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDocClick = (event: MouseEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const matches = customers.filter(
      (customer) =>
        !q ||
        customer.name.toLowerCase().includes(q) ||
        customer.aliases.some((alias) => alias.toLowerCase().includes(q)),
    );
    return matches.slice(0, 60);
  }, [customers, query]);

  const label = value || AGGREGATE_LABEL;

  return (
    <div className="relative" ref={containerRef}>
      <button
        className="btn-ghost min-w-[220px] justify-between"
        onClick={() => setOpen((prev) => !prev)}
      >
        <span className="truncate">{label}</span>
        <svg
          viewBox="0 0 24 24"
          className={`h-3.5 w-3.5 shrink-0 text-slate-400 transition-transform ${open ? "rotate-180" : ""}`}
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
        >
          <path d="M6 9l6 6 6-6" />
        </svg>
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-1.5 w-80 overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xl">
          <div className="border-b border-slate-100 p-2">
            <input
              autoFocus
              className="input w-full py-1.5 text-xs"
              placeholder="搜索客户名或别名…"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          <div className="max-h-72 overflow-y-auto py-1">
            <button
              className={`flex w-full items-center px-3 py-2 text-left text-sm hover:bg-slate-50 ${
                value === "" ? "font-medium text-indigo-700" : "text-slate-700"
              }`}
              onClick={() => {
                onChange("");
                setOpen(false);
                setQuery("");
              }}
            >
              {AGGREGATE_LABEL}
            </button>
            {filtered.map((customer) => (
              <button
                key={customer.name}
                className={`flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm hover:bg-slate-50 ${
                  value === customer.name ? "font-medium text-indigo-700" : "text-slate-700"
                }`}
                onClick={() => {
                  onChange(customer.name);
                  setOpen(false);
                  setQuery("");
                }}
              >
                <span className="truncate">{customer.name}</span>
                {customer.industries.l1 && (
                  <span className="shrink-0 text-[10px] text-slate-400">
                    {customer.industries.l1}
                  </span>
                )}
              </button>
            ))}
            {filtered.length === 0 && (
              <div className="px-3 py-6 text-center text-xs text-slate-400">
                没有匹配的客户
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
