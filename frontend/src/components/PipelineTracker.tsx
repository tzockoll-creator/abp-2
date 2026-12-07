import {
  CheckCircle2,
  Circle,
  Loader2,
  XCircle,
  Activity,
  AlertTriangle,
  RotateCw,
  Square,
} from "lucide-react";
import type { ScanDetail, ScanSummary, SignalSource, SourceResult } from "../types";

interface PipelineTrackerProps {
  activeScan: ScanDetail | null;
  recentScans: ScanSummary[];
  onSelectScan: (scanId: number) => void;
  onRetryScan?: (scanId: number, sources?: SignalSource[]) => Promise<void>;
  onCancelScan?: (scanId: number) => Promise<void>;
  isRetrying?: boolean;
}

const PIPELINE_STEPS = [
  { key: "generating_pain_queries", label: "Generating Pain Queries" },
  { key: "searching_posts", label: "Collecting Multi-Source Signals" },
  { key: "filtering_noise", label: "Precision & Noise Filtering" },
  { key: "scoring_signals", label: "Scoring & Backing Into Personas" },
  { key: "enriching_winners", label: "Enriching Winners" },
] as const;

const LEGACY_STEP_INDEX: Record<string, number> = {
  generating_personas: 0,
  discovering_profiles: 1,
  scraping_activity: 1,
  filtering_noise: 2,
  scoring_signals: 3,
};

function getStepState(
  stepIndex: number,
  currentStep: string,
  scanStatus: string
): "done" | "active" | "pending" | "failed" | "partial" {
  if (scanStatus === "partial") {
    if (stepIndex === 1) return "partial";
    return "done";
  }
  if (scanStatus === "completed" || currentStep === "completed") {
    return "done";
  }
  let activeIdx = PIPELINE_STEPS.findIndex((s) => s.key === currentStep);
  if (activeIdx === -1 && currentStep in LEGACY_STEP_INDEX) {
    activeIdx = LEGACY_STEP_INDEX[currentStep];
  }
  if (scanStatus === "failed" || scanStatus === "interrupted" || scanStatus === "cancelled") {
    if (activeIdx === -1) return stepIndex === 0 ? (scanStatus === "failed" ? "failed" : "partial") : "pending";
    if (stepIndex < activeIdx) return "done";
    if (stepIndex === activeIdx) return scanStatus === "failed" ? "failed" : "partial";
    return "pending";
  }
  if (currentStep === "queued") {
    return stepIndex === 0 ? "active" : "pending";
  }
  if (activeIdx === -1) return "pending";
  if (stepIndex < activeIdx) return "done";
  if (stepIndex === activeIdx) return "active";
  return "pending";
}

function getSourceBadgeClass(status: SourceResult["status"]): string {
  switch (status) {
    case "succeeded":
      return "border-emerald-500/30 bg-emerald-500/10 text-emerald-200";
    case "empty":
      return "border-slate-700 bg-slate-950 text-slate-300";
    case "skipped":
      return "border-amber-500/30 bg-amber-500/10 text-amber-200";
    case "failed":
      return "border-rose-500/40 bg-rose-950/50 text-rose-200";
  }
}

export function PipelineTracker({
  activeScan,
  recentScans,
  onSelectScan,
  onRetryScan,
  onCancelScan,
  isRetrying = false,
}: PipelineTrackerProps) {
  const stats = activeScan?.stats || {};
  const totalFiltered =
    (stats.duplicates_dropped || 0) +
    (stats.stale_dropped || 0) +
    (stats.noise_dropped || 0) +
    (stats.vendors_dropped || 0) +
    (stats.off_target_dropped || 0) +
    (stats.persona_dropped || 0);

  const sourceResults = stats.source_results || {};
  const sourceResultEntries = Object.entries(sourceResults) as [SignalSource, SourceResult][];
  const fallbackSourceCounts = Object.entries(stats.source_counts || {});

  const failedSources = sourceResultEntries
    .filter(([, res]) => res.status === "failed")
    .map(([src]) => src);
  const retryableSources = sourceResultEntries
    .filter(([, res]) => res.status === "failed" || res.status === "skipped")
    .map(([src]) => src);

  // Collect preserved warnings from source_warnings + source_results
  const warningItems: { source: string; message: string }[] = [];
  const seenWarn = new Set<string>();
  const addWarning = (source: string, message: string) => {
    const key = `${source}:${message}`;
    if (!message || seenWarn.has(key)) return;
    seenWarn.add(key);
    warningItems.push({ source, message });
  };
  for (const [src, warns] of Object.entries(stats.source_warnings || {})) {
    for (const w of warns || []) addWarning(src, w);
  }
  for (const [src, res] of sourceResultEntries) {
    for (const w of res.warnings || []) addWarning(src, w);
  }

  const retriesExhausted =
    Boolean(activeScan) &&
    (activeScan?.retry_count ?? 0) >= (activeScan?.max_retries ?? 3);

  const canRetry =
    Boolean(onRetryScan) &&
    Boolean(activeScan) &&
    !retriesExhausted &&
    activeScan?.status !== "queued" &&
    activeScan?.status !== "running" &&
    (activeScan?.status === "partial" ||
      activeScan?.status === "interrupted" ||
      activeScan?.status === "failed" ||
      activeScan?.status === "cancelled" ||
      retryableSources.length > 0);

  const canCancel =
    Boolean(onCancelScan) &&
    Boolean(activeScan) &&
    (activeScan?.status === "queued" || activeScan?.status === "running");

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/80 p-4 shadow-lg">
      <div className="mb-3 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Activity className="h-4 w-4 text-cyan-400" />
          <h3 className="text-xs font-semibold tracking-wider text-slate-200 uppercase">
            Pipeline Progress
          </h3>
        </div>

        {recentScans.length > 0 && (
          <select
            value={activeScan?.id || ""}
            onChange={(e) => {
              const id = Number(e.target.value);
              if (id) onSelectScan(id);
            }}
            className="max-w-[185px] truncate rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
          >
            {recentScans.map((sc) => (
              <option key={sc.id} value={sc.id}>
                #{sc.id} · {sc.account_name} ({sc.mode})
              </option>
            ))}
          </select>
        )}
      </div>

      {!activeScan ? (
        <p className="py-4 text-center text-xs text-slate-500">
          Enter a Product Pitch / Pain Point above to launch the multi-source discovery pipeline.
        </p>
      ) : (
        <>
          <div className="mb-3 flex items-center justify-between rounded-lg border border-slate-800/80 bg-slate-950/70 px-3 py-2">
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span className="truncate text-sm font-semibold text-slate-100">
                  {activeScan.account_name}
                </span>
                <span
                  className={`rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase ${
                    activeScan.mode === "live"
                      ? "bg-indigo-500/20 text-indigo-300 border border-indigo-500/30"
                      : "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                  }`}
                >
                  {activeScan.mode}
                </span>
              </div>
              {activeScan.step_detail && (
                <p className="mt-0.5 truncate text-[11px] text-slate-400" title={activeScan.step_detail}>
                  {activeScan.step_detail}
                </p>
              )}
            </div>

            <span
              className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${
                activeScan.status === "completed"
                  ? "bg-emerald-500/20 text-emerald-300"
                  : activeScan.status === "partial" || activeScan.status === "interrupted"
                  ? "bg-amber-500/20 text-amber-300"
                  : activeScan.status === "cancelled"
                  ? "bg-slate-700/60 text-slate-300"
                  : activeScan.status === "failed"
                  ? "bg-rose-500/20 text-rose-300"
                  : "bg-cyan-500/20 text-cyan-300"
              }`}
            >
              {activeScan.status}
            </span>
          </div>

          {activeScan.error_message && (
            <div
              className={`mb-3 rounded-lg border px-3 py-2 text-xs ${
                activeScan.status === "partial" || activeScan.status === "interrupted"
                  ? "border-amber-500/40 bg-amber-950/30 text-amber-200"
                  : "border-rose-500/40 bg-rose-950/40 text-rose-200"
              }`}
            >
              {activeScan.error_message}
            </div>
          )}

          {canCancel && activeScan && onCancelScan && (
            <div className="mb-3 flex items-center justify-between gap-2 rounded-lg border border-slate-700/80 bg-slate-950/60 px-3 py-2">
              <span className="text-[11px] text-slate-300">
                {activeScan.cancel_requested ? "Stopping scan safely..." : "Scan in progress"}
              </span>
              <button
                type="button"
                disabled={Boolean(activeScan.cancel_requested)}
                onClick={() => void onCancelScan(activeScan.id)}
                className="inline-flex items-center gap-1 rounded-md border border-rose-500/40 bg-rose-500/15 px-2.5 py-1 text-[11px] font-semibold text-rose-200 hover:bg-rose-500/25 disabled:opacity-50 transition-colors"
              >
                <Square className="h-3 w-3" />
                {activeScan.cancel_requested ? "Cancelling..." : "Cancel"}
              </button>
            </div>
          )}

          {canRetry && activeScan && onRetryScan && (
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-950/20 px-3 py-2">
              <span className="text-[11px] text-amber-200">
                {activeScan.status === "interrupted"
                  ? "Interrupted by restart — safe to recover"
                  : activeScan.status === "cancelled"
                  ? "Scan cancelled — resume remaining sources"
                  : failedSources.length > 0
                  ? `${failedSources.length} source${failedSources.length > 1 ? "s" : ""} failed`
                  : "Some sources did not complete"}
              </span>
              <button
                type="button"
                disabled={isRetrying}
                onClick={() =>
                  void onRetryScan(
                    activeScan.id,
                    activeScan.status === "interrupted" || activeScan.status === "cancelled"
                      ? undefined
                      : failedSources.length > 0
                      ? failedSources
                      : undefined
                  )
                }
                className="inline-flex items-center gap-1.5 rounded-md border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-[11px] font-semibold text-amber-200 hover:bg-amber-500/25 disabled:opacity-50 transition-colors"
              >
                <RotateCw className={`h-3 w-3 ${isRetrying ? "animate-spin" : ""}`} />
                {isRetrying
                  ? "Retrying..."
                  : activeScan.status === "interrupted"
                  ? "Recover Scan"
                  : "Retry Failed Sources"}
              </button>
            </div>
          )}

          <ol className="space-y-2">
            {PIPELINE_STEPS.map((step, idx) => {
              const state = getStepState(idx, activeScan.current_step, activeScan.status);
              const isOptionalSkipped =
                step.key === "enriching_winners" &&
                !activeScan.enrich_winners &&
                (activeScan.status === "completed" || activeScan.status === "partial");
              return (
                <li
                  key={step.key}
                  className={`flex items-center justify-between rounded-lg px-2.5 py-1.5 text-xs transition-colors ${
                    state === "active"
                      ? "bg-cyan-950/40 border border-cyan-500/30 text-cyan-200 font-medium"
                      : state === "partial"
                      ? "bg-amber-950/30 border border-amber-500/30 text-amber-200"
                      : state === "done"
                      ? "text-slate-300"
                      : state === "failed"
                      ? "bg-rose-950/30 text-rose-300"
                      : "text-slate-500"
                  }`}
                >
                  <span className="flex items-center gap-2">
                    {state === "done" && (
                      <CheckCircle2
                        className={`h-4 w-4 ${isOptionalSkipped ? "text-slate-500" : "text-emerald-400"}`}
                      />
                    )}
                    {state === "partial" && (
                      <AlertTriangle className="h-4 w-4 text-amber-400" />
                    )}
                    {state === "active" && (
                      <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
                    )}
                    {state === "failed" && <XCircle className="h-4 w-4 text-rose-400" />}
                    {state === "pending" && <Circle className="h-4 w-4 text-slate-700" />}
                    <span>
                      {idx + 1}. {step.label}
                    </span>
                  </span>
                  {isOptionalSkipped && (
                    <span className="text-[10px] text-slate-500">optional · off</span>
                  )}
                </li>
              );
            })}
          </ol>

          {/* Per-Source Outcome Badges */}
          {sourceResultEntries.length > 0 ? (
            <div className="mt-3 flex flex-wrap gap-1.5 border-t border-slate-800/80 pt-2.5">
              {sourceResultEntries.map(([src, res]) => {
                const detailLabel =
                  res.status === "succeeded"
                    ? String(res.items_collected)
                    : res.status === "empty"
                    ? "0 findings"
                    : res.status === "skipped"
                    ? "skipped"
                    : "failed";
                return (
                  <span
                    key={src}
                    title={res.error || (res.warnings?.length ? res.warnings.join(" | ") : `${src}: ${res.status}`)}
                    className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] ${getSourceBadgeClass(
                      res.status
                    )}`}
                  >
                    <span>{src}:</span>
                    <span className="font-mono font-semibold">{detailLabel}</span>
                    {(res.status === "failed" || res.status === "skipped") &&
                      onRetryScan &&
                      activeScan.status !== "queued" &&
                      activeScan.status !== "running" && (
                        <button
                          type="button"
                          disabled={isRetrying}
                          onClick={() => void onRetryScan(activeScan.id, [src])}
                          className="ml-0.5 rounded px-1 text-[9px] underline hover:text-white disabled:opacity-50"
                          title={`Retry ${src} only`}
                        >
                          retry
                        </button>
                      )}
                  </span>
                );
              })}
            </div>
          ) : (
            fallbackSourceCounts.length > 0 && (
              <div className="mt-3 flex flex-wrap gap-1 border-t border-slate-800/80 pt-2.5">
                {fallbackSourceCounts.map(([src, cnt]) => (
                  <span
                    key={src}
                    className="rounded border border-slate-800 bg-slate-950 px-1.5 py-0.5 text-[10px] text-slate-300"
                  >
                    {src}: <span className="font-mono text-cyan-300">{cnt}</span>
                  </span>
                ))}
              </div>
            )
          )}

          {/* Preserved Collector Warnings */}
          {warningItems.length > 0 && (
            <div className="mt-2.5 space-y-1 rounded-lg border border-amber-500/30 bg-amber-950/25 px-2.5 py-2 text-[11px] text-amber-200/90">
              <div className="flex items-center gap-1.5 font-semibold text-amber-300">
                <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                <span>Collector Warnings ({warningItems.length})</span>
              </div>
              <ul className="space-y-0.5 pl-4 text-[10px] list-disc">
                {warningItems.slice(0, 6).map((item, idx) => (
                  <li key={`${item.source}-${idx}`}>
                    <span className="font-mono text-amber-300">{item.source}:</span> {item.message}
                  </li>
                ))}
                {warningItems.length > 6 && (
                  <li className="text-amber-300/80">
                    +{warningItems.length - 6} more warning(s)
                  </li>
                )}
              </ul>
            </div>
          )}

          <div className="mt-3 grid grid-cols-4 gap-1.5 border-t border-slate-800/80 pt-3 text-center">
            <div className="rounded-md bg-slate-950/70 p-1.5">
              <div className="text-sm font-bold text-slate-100">
                {stats.activities_scraped ?? 0}
              </div>
              <div className="text-[10px] text-slate-400">Collected</div>
            </div>
            <div className="rounded-md bg-slate-950/70 p-1.5">
              <div className="text-sm font-bold text-amber-300">{totalFiltered}</div>
              <div className="text-[10px] text-slate-400">Filtered</div>
            </div>
            <div className="rounded-md bg-slate-950/70 p-1.5">
              <div className="text-sm font-bold text-cyan-300">
                {stats.profiles_discovered ?? 0}
              </div>
              <div className="text-[10px] text-slate-400">People</div>
            </div>
            <div className="rounded-md bg-slate-950/70 p-1.5">
              <div className="text-sm font-bold text-emerald-400">
                {stats.high_intent_signals ?? 0}
              </div>
              <div className="text-[10px] text-slate-400">Signals</div>
            </div>
          </div>

          {((activeScan.retry_count ?? 0) > 0 || (activeScan.cost_estimate_usd ?? 0) > 0) && (
            <div className="mt-2 flex items-center justify-between text-[10px] text-slate-400">
              <span>
                Retries: {activeScan.retry_count ?? 0}/{activeScan.max_retries ?? 3}
              </span>
              {(activeScan.cost_estimate_usd ?? 0) > 0 && (
                <span>Est. spend: ${(activeScan.cost_estimate_usd ?? 0).toFixed(3)}</span>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
