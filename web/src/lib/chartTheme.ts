import type { EChartsCoreOption } from "echarts/core";

/** ECharts cannot resolve CSS variables, so the canvas theme is passed as colors. */
export interface ChartTheme {
  dark: boolean;
  axisLine: string;
  splitLine: string;
  axisLabel: string;
  legendText: string;
  titleText: string;
  tooltipBackground: string;
  tooltipBorder: string;
  tooltipText: string;
  tooltipShadow: string;
}

export function chartTheme(dark: boolean): ChartTheme {
  return dark
    ? {
        dark,
        axisLine: "#2a3342",
        splitLine: "#1c2331",
        axisLabel: "#8a95a5",
        legendText: "#9aa5b4",
        titleText: "#eef2f7",
        tooltipBackground: "rgba(18,23,34,0.96)",
        tooltipBorder: "#2a3342",
        tooltipText: "#e2e8f0",
        tooltipShadow: "0 4px 16px rgba(0,0,0,.45)",
      }
    : {
        dark,
        axisLine: "#e2e8f0",
        splitLine: "#f1f5f9",
        axisLabel: "#94a3b8",
        legendText: "#64748b",
        titleText: "#0f172a",
        tooltipBackground: "rgba(255,255,255,0.96)",
        tooltipBorder: "#e2e8f0",
        tooltipText: "#334155",
        tooltipShadow: "0 4px 16px rgba(15,23,42,.08)",
      };
}

type OptionRecord = Record<string, unknown>;

function isRecord(value: unknown): value is OptionRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Fill missing option fields with theme defaults. Explicit values from the
 * page (or from a backend-generated chart) always win, so caller formatting
 * and palettes are preserved while text/grid colors follow the UI theme.
 */
function applyDefaults(option: unknown, defaults: unknown): unknown {
  if (Array.isArray(option)) {
    return option.map((item) =>
      applyDefaults(item, Array.isArray(defaults) ? defaults[0] : defaults),
    );
  }
  if (!isRecord(option)) return option;
  const output: OptionRecord = { ...option };
  if (!isRecord(defaults)) return output;
  for (const [key, value] of Object.entries(defaults)) {
    output[key] = key in output ? applyDefaults(output[key], value) : value;
  }
  return output;
}

export function themeChartOption(
  option: EChartsCoreOption,
  dark: boolean,
): EChartsCoreOption {
  const theme = chartTheme(dark);
  const defaults = {
    backgroundColor: "transparent",
    textStyle: { color: theme.axisLabel },
    title: { textStyle: { color: theme.titleText } },
    tooltip: {
      backgroundColor: theme.tooltipBackground,
      borderColor: theme.tooltipBorder,
      textStyle: { color: theme.tooltipText },
      extraCssText: `box-shadow:${theme.tooltipShadow};border-radius:8px;`,
    },
    legend: { textStyle: { color: theme.legendText } },
    xAxis: {
      axisLine: { lineStyle: { color: theme.axisLine } },
      axisLabel: { color: theme.axisLabel },
      splitLine: { lineStyle: { color: theme.splitLine } },
    },
    yAxis: {
      axisLine: { lineStyle: { color: theme.axisLine } },
      axisLabel: { color: theme.axisLabel },
      splitLine: { lineStyle: { color: theme.splitLine } },
    },
  };
  return applyDefaults(option, defaults) as EChartsCoreOption;
}
