import type {
  DismissReason,
  HealthStatus,
  ScanCreatePayload,
  ScanDetail,
  ScanSummary,
  SignalItem,
  SignalPageResponse,
  SignalScope,
  SignalSource,
  SignalStatus,
} from "./types";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "http://localhost:8000";

async function parseResponse<T>(resp: Response): Promise<T> {
  if (!resp.ok) {
    let message = `Request failed (${resp.status})`;
    try {
      const data = await resp.json();
      if (typeof data?.detail === "string") {
        message = data.detail;
      } else if (typeof data?.detail?.message === "string") {
        message = data.detail.message;
      }
    } catch {
      // ignore non-JSON error body
    }
    throw new Error(message);
  }
  return resp.json() as Promise<T>;
}

export async function fetchHealth(): Promise<HealthStatus> {
  const resp = await fetch(`${API_BASE}/api/health`);
  return parseResponse<HealthStatus>(resp);
}

export async function createScan(payload: ScanCreatePayload): Promise<ScanDetail> {
  const resp = await fetch(`${API_BASE}/api/scans`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse<ScanDetail>(resp);
}

export async function fetchScans(limit = 25): Promise<ScanSummary[]> {
  const resp = await fetch(`${API_BASE}/api/scans?limit=${limit}`);
  return parseResponse<ScanSummary[]>(resp);
}

export async function fetchScan(scanId: number): Promise<ScanDetail> {
  const resp = await fetch(`${API_BASE}/api/scans/${scanId}`);
  return parseResponse<ScanDetail>(resp);
}

export async function retryScan(
  scanId: number,
  payload?: { sources?: SignalSource[] }
): Promise<ScanDetail> {
  const resp = await fetch(`${API_BASE}/api/scans/${scanId}/retry`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload ?? {}),
  });
  return parseResponse<ScanDetail>(resp);
}

export async function cancelScan(scanId: number): Promise<ScanDetail> {
  const resp = await fetch(`${API_BASE}/api/scans/${scanId}/cancel`, {
    method: "POST",
  });
  return parseResponse<ScanDetail>(resp);
}

export interface SignalQueryFilters {
  scanId?: number | null;
  source?: SignalSource | "all";
  scope?: SignalScope | "all";
  minConfidence?: number;
  status?: SignalStatus | "all";
}

function buildSignalQueryParams(
  filters: SignalQueryFilters & { limit?: number; offset?: number }
): URLSearchParams {
  const params = new URLSearchParams();
  if (filters.scanId) {
    params.set("scan_id", String(filters.scanId));
  }
  if (filters.source && filters.source !== "all") {
    params.set("source", filters.source);
  }
  if (filters.scope && filters.scope !== "all") {
    params.set("scope", filters.scope);
  }
  if (typeof filters.minConfidence === "number") {
    params.set("min_confidence", filters.minConfidence.toFixed(2));
  }
  if (filters.status && filters.status !== "all") {
    params.set("status", filters.status);
  }
  if (typeof filters.limit === "number") {
    params.set("limit", String(filters.limit));
  }
  if (typeof filters.offset === "number") {
    params.set("offset", String(filters.offset));
  }
  return params;
}

export async function fetchSignals(
  filters: SignalQueryFilters & { limit?: number; offset?: number; signal?: AbortSignal }
): Promise<SignalItem[]> {
  const params = buildSignalQueryParams(filters);
  const resp = await fetch(`${API_BASE}/api/signals?${params.toString()}`, {
    signal: filters.signal,
  });
  return parseResponse<SignalItem[]>(resp);
}

export async function fetchSignalsPage(
  filters: SignalQueryFilters & { limit?: number; offset?: number; signal?: AbortSignal }
): Promise<SignalPageResponse> {
  const params = buildSignalQueryParams(filters);
  const resp = await fetch(`${API_BASE}/api/signals/page?${params.toString()}`, {
    signal: filters.signal,
  });
  return parseResponse<SignalPageResponse>(resp);
}

export function getSignalsCsvUrl(filters: SignalQueryFilters): string {
  const params = buildSignalQueryParams(filters);
  return `${API_BASE}/api/signals/export.csv?${params.toString()}`;
}

export async function patchSignal(
  signalId: number,
  patch: { status?: SignalStatus; agent_notes?: string; dismiss_reason?: DismissReason | null }
): Promise<SignalItem> {
  const resp = await fetch(`${API_BASE}/api/signals/${signalId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  return parseResponse<SignalItem>(resp);
}
