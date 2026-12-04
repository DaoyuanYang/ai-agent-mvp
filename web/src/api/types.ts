export type Role = "admin" | "manager" | "member";

export interface Range {
  from?: string;
  to?: string;
}

export interface User {
  id: string;
  name: string;
  email: string | null;
  avatar_url: string | null;
  role: Role;
}

export interface Me {
  user: User;
  scope: { all: boolean; customer_count: number };
}

export interface Industries {
  l1: string | null;
  l2: string | null;
}

export interface CustomerListItem {
  id: string;
  name: string;
  industries: Industries;
  aliases: string[];
}

export interface CustomerList {
  customers: CustomerListItem[];
  industries: { l1: string[]; l2: string[] };
}

export interface Series {
  name: string;
  data: number[];
  total: number;
  color: string;
}

export interface Kpi {
  totalAll: number;
  avgDaily: number;
  days: number;
  productCount: number;
}

export interface Dashboard {
  customer: { id: string; name: string };
  dates: string[];
  series: Series[];
  kpi: Kpi;
  peakDay: { date: string; total: number };
  topProducts: { name: string; total: number; ratio: number }[];
  syncedAt: string | null;
  dataMaxDate: string | null;
}

export interface QuotaMetric {
  totalQuota: string | null;
  serviceStartDate: string | null;
  serviceEndDate: string | null;
  timeProgress: number | null;
  forecastProgress: number | null;
  currentProgress: number | null;
  quotaRemainingDays: number | null;
  actualRemainingDays: number | null;
}

export interface QuotaSummary {
  customerName: string;
  scrapeTime: string | null;
  scrapeBatch: string | null;
  dataSource: string | null;
  aiGeneral: QuotaMetric | null;
  ailySpecial: QuotaMetric | null;
  maxForecastProgress: number | null;
  maxBurnRate: number | null;
}

export interface QuotaSummaryResponse {
  data: QuotaSummary | null;
  syncedAt: string;
}

export interface CompareEntry {
  name: string;
  dates: string[];
  daily: number[];
  kpi: { totalAll: number; avgDaily: number; days: number };
}

export interface CompareResponse {
  customers: CompareEntry[];
  syncedAt: string | null;
  dataMaxDate: string | null;
}

export type Severity = "destructive" | "warning" | "info" | "success";

export interface QuotaLite {
  worstMetric: "ai_general" | "aily_special";
  forecastProgress: number | null;
  burnRate: number | null;
  severity: Severity | null;
}

export interface MyCustomer {
  customerId: string;
  customerName: string;
  roles: Record<string, { openId?: string | null; name?: string | null } | null>;
  myRoles: string[];
  syncedAt: string | null;
  industries: Industries | null;
  quotaSummary: QuotaLite | null;
}
