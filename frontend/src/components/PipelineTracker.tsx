import { CheckCircle2, Circle, Loader2, XCircle, Activity } from "lucide-react";
import type { ScanDetail, ScanSummary } from "../types";

interface PipelineTrackerProps {
  activeScan: ScanDetail | null;
  recentScans: ScanSummary[];
  onSelectScan: (scanId: number) => void;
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
): "done" | "active" | "pending" | "failed" {
  if (scanStatus === "completed" || currentStep === "completed") {
    return "done";
  }
  let activeIdx = PIPELINE_STEPS.findIndex((s) => s.key === currentStep);
  if (activeIdx === -1 && currentStep in LEGACY_STEP_INDEX) {
    activeIdx = LEGACY_STEP_INDEX[currentStep];
  }
  if (scanStatus === "failed") {
    if (activeIdx === -1) return stepIndex === 0 ? "failed" : "pending";
    if (stepIndex < activeIdx) return "done";
    if (stepIndex === activeIdx) return "failed";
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

export function PipelineTracker({
  activeScan,
  recentScans,
  onSelectScan,
}: PipelineTrackerProps) {
  const stats = activeScan?.stats || {};
  const totalFiltered =
    (stats.duplicates_dropped || 0) +
    (stats.stale_dropped || 0) +
    (stats.noise_dropped || 0) +
    (stats.vendors_dropped || 0) +
    (stats.off_target_dropped || 0) +
    (stats.persona_dropped || 0);

  const sourceCounts = stats.source_counts || {};
  const sourceEntries = Object.entries(sourceCounts);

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
                <p className="mt-0.5 truncate text-[11px] text-slate-400">
                  {activeScan.step_detail}
                </p>
              )}
            </div>

            <span
              className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${
                activeScan.status === "completed"
                  ? "bg-emerald-500/20 text-emerald-300"
                  : activeScan.status === "failed"
                  ? "bg-rose-500/20 text-rose-300"
                  : "bg-cyan-500/20 text-cyan-300"
              }`}
            >
              {activeScan.status}
            </span>
          </div>

          {activeScan.error_message && (
            <div className="mb-3 rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200">
              {activeScan.error_message}
            </div>
          )}

          <ol className="space-y-2">
            {PIPELINE_STEPS.map((step, idx) => {
              const state = getStepState(idx, activeScan.current_step, activeScan.status);
              const isOptionalSkipped =
                step.key === "enriching_winners" &&
                !activeScan.enrich_winners &&
                activeScan.status === "completed";
              return (
                <li
                  key={step.key}
                  className={`flex items-center justify-between rounded-lg px-2.5 py-1.5 text-xs transition-colors ${
                    state === "active"
                      ? "bg-cyan-950/40 border border-cyan-500/30 text-cyan-200 font-medium"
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

          {sourceEntries.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-1 border-t border-slate-800/80 pt-2.5">
              {sourceEntries.map(([src, cnt]) => (
                <span
                  key={src}
                  className="rounded border border-slate-800 bg-slate-950 px-1.5 py-0.5 text-[10px] text-slate-300"
                >
                  {src}: <span className="font-mono text-cyan-300">{cnt}</span>
                </span>
              ))}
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
        </>
      )}
    </div>
  );
}
