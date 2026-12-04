import type { Range } from "./types";

const API_BASE = "/api";

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string) {
    super(code);
    this.status = status;
    this.code = code;
  }
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  });
  if (!response.ok) {
    if (response.status === 401) {
      window.dispatchEvent(new Event("xq:unauthorized"));
    }
    let code = response.statusText;
    try {
      const body = await response.json();
      if (typeof body?.detail === "string") code = body.detail;
    } catch {
      /* keep status text */
    }
    throw new ApiError(response.status, code);
  }
  return (await response.json()) as T;
}

export function query(params: object): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params) as [
    string,
    string | string[] | undefined | null,
  ][]) {
    if (value === undefined || value === null || value === "") continue;
    if (Array.isArray(value)) {
      for (const item of value) search.append(key, item);
    } else {
      search.set(key, value);
    }
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const api = {
  me: () => request<import("./types").Me>("/me"),

  devLogin: (body: { name: string; role: string; open_id?: string }) =>
    request<import("./types").User>("/auth/dev-login", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  logout: () => request<{ ok: boolean }>("/auth/logout", { method: "POST" }),

  customers: (search?: string) =>
    request<import("./types").CustomerList>(
      `/dashboard/customers${query({ search })}`,
    ),

  overview: (range: Range) =>
    request<import("./types").Dashboard>(`/dashboard/overview${query(range)}`),

  customer: (name: string, range: Range) =>
    request<import("./types").Dashboard>(
      `/dashboard/customers/${encodeURIComponent(name)}${query(range)}`,
    ),

  quotaSummary: (name: string) =>
    request<import("./types").QuotaSummaryResponse>(
      `/dashboard/customers/${encodeURIComponent(name)}/quota-summary`,
    ),

  compare: (names: string[], range: Range) =>
    request<import("./types").CompareResponse>(
      `/dashboard/compare${query({ names, ...range })}`,
    ),

  myCustomers: () => request<import("./types").MyCustomer[]>("/my-customers"),
};
