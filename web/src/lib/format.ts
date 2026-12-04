const numberFmt = new Intl.NumberFormat("zh-CN");

export function fmtNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return numberFmt.format(Math.round(value));
}

export function fmtCompact(value: number): string {
  if (Math.abs(value) >= 1e8) return `${(value / 1e8).toFixed(2)}亿`;
  if (Math.abs(value) >= 1e4) return `${(value / 1e4).toFixed(1)}万`;
  return numberFmt.format(Math.round(value));
}

export function fmtPercent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined) return "—";
  return `${value.toFixed(digits)}%`;
}

export function fmtRatio(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `${value.toFixed(2)}x`;
}

export function fmtDate(value: string | null | undefined): string {
  if (!value) return "—";
  return value.slice(0, 10);
}

export function shiftDate(iso: string, days: number): string {
  const date = new Date(`${iso}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

export function daysBetween(fromIso: string, toIso: string): number {
  const from = Date.parse(`${fromIso}T00:00:00Z`);
  const to = Date.parse(`${toIso}T00:00:00Z`);
  return Math.round((to - from) / 86_400_000) + 1;
}

export function downloadCsv(filename: string, rows: (string | number | null)[][]): void {
  const escape = (cell: string | number | null) => {
    const text = cell === null || cell === undefined ? "" : String(cell);
    return /[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
  };
  const content = rows.map((row) => row.map(escape).join(",")).join("\r\n");
  const blob = new Blob([`﻿${content}`], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}

export const SEVERITY_STYLE: Record<
  string,
  { label: string; chip: string; bar: string }
> = {
  destructive: {
    label: "额度危险",
    chip: "bg-rose-50 text-rose-700",
    bar: "bg-rose-500",
  },
  warning: { label: "消耗偏快", chip: "bg-amber-50 text-amber-700", bar: "bg-amber-500" },
  info: { label: "正常偏快", chip: "bg-sky-50 text-sky-700", bar: "bg-sky-500" },
  success: { label: "健康", chip: "bg-emerald-50 text-emerald-700", bar: "bg-emerald-500" },
};

export const ROLE_LABEL: Record<string, string> = {
  admin: "管理员",
  manager: "经理",
  member: "成员",
};
