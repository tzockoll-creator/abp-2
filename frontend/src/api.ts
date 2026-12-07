import type {
  AccountBriefResponse,
  AccountCreatePayload,
  AccountItem,
  AccountListResponse,
  AccountPrioritiesResponse,
  BuyingCommitteeDiscoverPayload,
  BuyingCommitteeDiscoverResponse,
  BuyingCommitteeResponse,
  CsvImportCommitResponse,
  CsvImportPreviewResponse,
  CsvImportResolution,
  DismissReason,
  HealthStatus,
  ManualStakeholderCreatePayload,
  PriorityWeights,
  ProductProfile,
  ProductProfileCreatePayload,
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

// ---------------------------------------------------------------------------
// Phase 2: Book of Business Accounts & CSV Import
// ---------------------------------------------------------------------------

export async function fetchAccounts(filters?: {
  search?: string;
  territory?: string;
  owner?: string;
  limit?: number;
  offset?: number;
}): Promise<AccountListResponse> {
  const params = new URLSearchParams();
  if (filters?.search) params.set("search", filters.search);
  if (filters?.territory) params.set("territory", filters.territory);
  if (filters?.owner) params.set("owner", filters.owner);
  if (typeof filters?.limit === "number") params.set("limit", String(filters.limit));
  if (typeof filters?.offset === "number") params.set("offset", String(filters.offset));
  const resp = await fetch(`${API_BASE}/api/accounts?${params.toString()}`);
  return parseResponse<AccountListResponse>(resp);
}

export async function createAccount(payload: AccountCreatePayload): Promise<AccountItem> {
  const resp = await fetch(`${API_BASE}/api/accounts`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse<AccountItem>(resp);
}

export async function patchAccount(
  accountId: number,
  patch: Partial<AccountCreatePayload>
): Promise<AccountItem> {
  const resp = await fetch(`${API_BASE}/api/accounts/${accountId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  return parseResponse<AccountItem>(resp);
}

export async function deleteAccount(accountId: number): Promise<void> {
  const resp = await fetch(`${API_BASE}/api/accounts/${accountId}`, {
    method: "DELETE",
  });
  if (!resp.ok) {
    throw new Error(`Failed to delete account (${resp.status})`);
  }
}

export async function previewAccountsCsv(
  csvText: string,
  columnMapping?: Record<string, string>
): Promise<CsvImportPreviewResponse> {
  const resp = await fetch(`${API_BASE}/api/accounts/import/preview`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      csv_text: csvText,
      column_mapping: columnMapping,
    }),
  });
  return parseResponse<CsvImportPreviewResponse>(resp);
}

export async function commitAccountsCsv(
  csvText: string,
  columnMapping?: Record<string, string>,
  resolutions?: Record<string, CsvImportResolution>
): Promise<CsvImportCommitResponse> {
  const resp = await fetch(`${API_BASE}/api/accounts/import/commit`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      csv_text: csvText,
      column_mapping: columnMapping,
      resolutions: resolutions ?? {},
    }),
  });
  return parseResponse<CsvImportCommitResponse>(resp);
}

// ---------------------------------------------------------------------------
// Phase 3: Product Profiles, Explainable Account Priorities & Account Briefs
// ---------------------------------------------------------------------------

export async function fetchProductProfiles(): Promise<ProductProfile[]> {
  const resp = await fetch(`${API_BASE}/api/product-profiles`);
  return parseResponse<ProductProfile[]>(resp);
}

export async function createProductProfile(
  payload: ProductProfileCreatePayload
): Promise<ProductProfile> {
  const resp = await fetch(`${API_BASE}/api/product-profiles`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse<ProductProfile>(resp);
}

export async function deleteProductProfile(profileId: number): Promise<void> {
  const resp = await fetch(`${API_BASE}/api/product-profiles/${profileId}`, {
    method: "DELETE",
  });
  if (!resp.ok) {
    throw new Error(`Failed to delete product profile (${resp.status})`);
  }
}

export async function fetchAccountPriorities(options?: {
  productProfileId?: number | null;
  limit?: number;
  weights?: Partial<PriorityWeights>;
  saveSnapshots?: boolean;
}): Promise<AccountPrioritiesResponse> {
  const params = new URLSearchParams();
  if (options?.productProfileId) {
    params.set("product_profile_id", String(options.productProfileId));
  }
  if (typeof options?.limit === "number") {
    params.set("limit", String(options.limit));
  }
  if (options?.weights) {
    if (typeof options.weights.fit === "number") params.set("w_fit", options.weights.fit.toFixed(2));
    if (typeof options.weights.timing === "number") params.set("w_timing", options.weights.timing.toFixed(2));
    if (typeof options.weights.evidence === "number") params.set("w_evidence", options.weights.evidence.toFixed(2));
    if (typeof options.weights.access === "number") params.set("w_access", options.weights.access.toFixed(2));
    if (typeof options.weights.disqualifiers === "number") {
      params.set("w_disqualifiers", options.weights.disqualifiers.toFixed(2));
    }
  }
  if (options?.saveSnapshots) {
    params.set("save_snapshots", "true");
  }
  const resp = await fetch(`${API_BASE}/api/priorities?${params.toString()}`);
  return parseResponse<AccountPrioritiesResponse>(resp);
}

export async function fetchAccountBrief(
  accountId: number,
  productProfileId?: number | null
): Promise<AccountBriefResponse> {
  const params = new URLSearchParams();
  if (productProfileId) {
    params.set("product_profile_id", String(productProfileId));
  }
  const resp = await fetch(`${API_BASE}/api/accounts/${accountId}/brief?${params.toString()}`);
  return parseResponse<AccountBriefResponse>(resp);
}

export async function fetchBuyingCommittee(
  accountId: number
): Promise<BuyingCommitteeResponse> {
  const resp = await fetch(`${API_BASE}/api/accounts/${accountId}/buying-committee`);
  return parseResponse<BuyingCommitteeResponse>(resp);
}

export async function discoverBuyingCommittee(
  accountId: number,
  payload: BuyingCommitteeDiscoverPayload
): Promise<BuyingCommitteeDiscoverResponse> {
  const resp = await fetch(
    `${API_BASE}/api/accounts/${accountId}/buying-committee/discover`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return parseResponse<BuyingCommitteeDiscoverResponse>(resp);
}

export async function addManualStakeholder(
  accountId: number,
  payload: ManualStakeholderCreatePayload
): Promise<{ person_id: number; buying_committee: BuyingCommitteeResponse }> {
  const resp = await fetch(`${API_BASE}/api/accounts/${accountId}/stakeholders`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse<{ person_id: number; buying_committee: BuyingCommitteeResponse }>(resp);
}
