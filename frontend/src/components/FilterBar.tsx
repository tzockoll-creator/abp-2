import { Download, SlidersHorizontal, Layers, List } from "lucide-react";
import type { ScanSummary, SignalSource, SignalStatus } from "../types";

interface FilterBarProps {
  scans: ScanSummary[];
  selectedScanId: number | null;
  onScanChange: (scanId: number | null) => void;
  selectedSource: SignalSource | "all";
  onSourceChange: (source: SignalSource | "all") => void;
  viewMode: "account" | "flat";
  onViewModeChange: (mode: "account" | "flat") => void;
  minConfidence: number;
  onMinConfidenceChange: (value: number) => void;
  selectedStatus: SignalStatus | "all";
  onStatusChange: (status: SignalStatus | "all") => void;
  statusCounts: Record<string, number>;
  sourceCounts: Record<string, number>;
  csvExportUrl: string;
}

const STATUS_TABS: { key: SignalStatus | "all"; label: string }[] = [
  { key: "all", label: "All" },
  { key: "new", label: "New" },
  { key: "queued", label: "Queued" },
  { key: "reviewed", label: "Reviewed" },
  { key: "actioned", label: "Actioned" },
  { key: "dismissed", label: "Dismissed" },
];

const SOURCE_PILLS: { key: SignalSource | "all"; label: string }[] = [
  { key: "all", label: "All Sources" },
  { key: "linkedin", label: "LinkedIn" },
  { key: "jobs", label: "Jobs" },
  { key: "news_blogs", label: "News & Blogs" },
  { key: "sec_edgar", label: "SEC / Earnings" },
  { key: "talks", label: "Talks" },
  { key: "github", label: "GitHub" },
];

export function FilterBar({
  scans,
  selectedScanId,
  onScanChange,
  selectedSource,
  onSourceChange,
  viewMode,
  onViewModeChange,
  minConfidence,
  onMinConfidenceChange,
  selectedStatus,
  onStatusChange,
  statusCounts,
  sourceCounts,
  csvExportUrl,
}: FilterBarProps) {
  return (
    <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/80 p-4 shadow-lg">
      <div className="flex flex-wrap items-center justify-between gap-3">
        {/* Status Tabs */}
        <div className="flex flex-wrap items-center gap-1 rounded-lg border border-slate-800 bg-slate-950 p-1">
          {STATUS_TABS.map((tab) => {
            const active = selectedStatus === tab.key;
            const count = statusCounts[tab.key] ?? 0;
            return (
              <button
                key={tab.key}
                type="button"
                onClick={() => onStatusChange(tab.key)}
                className={`flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
                  active
                    ? "bg-slate-800 text-emerald-300 shadow-sm"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                <span>{tab.label}</span>
                <span
                  className={`rounded-full px-1.5 py-0.5 text-[10px] ${
                    active ? "bg-emerald-500/20 text-emerald-300" : "bg-slate-900 text-slate-500"
                  }`}
                >
                  {count}
                </span>
              </button>
            );
          })}
        </div>

        {/* Right Controls: View Mode + Scan Selector + Confidence Slider + CSV */}
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex items-center rounded-lg border border-slate-800 bg-slate-950 p-0.5">
            <button
              type="button"
              onClick={() => onViewModeChange("account")}
              title="Group by Account (Account Context + Rolled-Up Person Signals)"
              className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium transition-colors ${
                viewMode === "account"
                  ? "bg-slate-800 text-cyan-300"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <Layers className="h-3 w-3" />
              Accounts
            </button>
            <button
              type="button"
              onClick={() => onViewModeChange("flat")}
              title="Flat chronological / confidence-ranked feed"
              className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium transition-colors ${
                viewMode === "flat"
                  ? "bg-slate-800 text-cyan-300"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <List className="h-3 w-3" />
              Flat
            </button>
          </div>

          <div className="flex items-center gap-1.5">
            <SlidersHorizontal className="h-3.5 w-3.5 text-slate-400" />
            <select
              value={selectedScanId ?? "all"}
              onChange={(e) => {
                const val = e.target.value;
                onScanChange(val === "all" ? null : Number(val));
              }}
              className="max-w-[180px] truncate rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
            >
              <option value="all">All Scans</option>
              {scans.map((s) => (
                <option key={s.id} value={s.id}>
                  Scan #{s.id} · {s.account_name}
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-1.5">
            <label className="text-xs font-medium text-slate-400 whitespace-nowrap">
              Min Conf:
            </label>
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={minConfidence}
              onChange={(e) => onMinConfidenceChange(Number(e.target.value))}
              className="h-1.5 w-20 cursor-pointer accent-emerald-500"
            />
            <span className="w-8 text-right font-mono text-xs font-semibold text-emerald-400">
              {minConfidence.toFixed(2)}
            </span>
          </div>

          <a
            href={csvExportUrl}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:border-slate-600 hover:bg-slate-800 transition-colors"
            title="Download filtered signals as CSV for Clay, Apollo, HubSpot, or Sheets"
          >
            <Download className="h-3.5 w-3.5 text-cyan-400" />
            CSV
          </a>
        </div>
      </div>

      {/* Source Filter Pills */}
      <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-800/70 pt-2.5">
        {SOURCE_PILLS.map((pill) => {
          const active = selectedSource === pill.key;
          const cnt =
            pill.key === "all"
              ? Object.values(sourceCounts).reduce((a, b) => a + b, 0)
              : sourceCounts[pill.key] ?? 0;
          return (
            <button
              key={pill.key}
              type="button"
              onClick={() => onSourceChange(pill.key)}
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                active
                  ? "border-cyan-500/40 bg-cyan-500/15 text-cyan-200"
                  : "border-slate-800 bg-slate-950/70 text-slate-400 hover:border-slate-700 hover:text-slate-200"
              }`}
            >
              <span>{pill.label}</span>
              <span className="text-[10px] opacity-75">{cnt}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
