import { useEffect, useState, type FormEvent } from "react";
import { Play, Sparkles, Zap, AlertTriangle } from "lucide-react";
import type { AccountItem, HealthStatus, ScanCreatePayload, SignalSource } from "../types";

interface NewScanFormProps {
  onSubmit: (payload: ScanCreatePayload) => Promise<void>;
  isSubmitting: boolean;
  health: HealthStatus | null;
  preselectedAccounts?: AccountItem[];
  onClearPreselected?: () => void;
}

const SAMPLE_PITCH =
  "We automate shipment exception triage, multi-portal freight tracking, and three-way invoice reconciliation for supply chain and finance teams.";
const SAMPLE_BOOK =
  "Northstar Freight, Lone Star Distribution, Gulf Coast Logistics, Red River Retail Group, Brazos Supply Co";
const SAMPLE_TERRITORY = "Texas";

const SOURCE_OPTIONS: { key: SignalSource; label: string; hint: string }[] = [
  { key: "linkedin", label: "LinkedIn", hint: "Apify post & comment search (person)" },
  { key: "jobs", label: "Job Postings", hint: "Serper ATS X-Ray (account)" },
  { key: "news_blogs", label: "News & Blogs", hint: "Serper news & eng blogs (account)" },
  { key: "sec_edgar", label: "SEC / Earnings", hint: "Free SEC EDGAR + Serper transcripts (account)" },
  { key: "talks", label: "Talks & YouTube", hint: "Serper conference talks & YouTube (person)" },
  { key: "github", label: "GitHub", hint: "Free GitHub API org repos & READMEs (account)" },
];

const DEFAULT_SELECTED_SOURCES: SignalSource[] = ["linkedin", "jobs", "news_blogs"];

const JUNK_SUFFIX_ONLY = new Set([
  "llc",
  "inc",
  "inc.",
  "corp",
  "corp.",
  "ltd",
  "ltd.",
  "co",
  "co.",
  "lp",
  "llp",
]);

function parseAccountList(raw: string): string[] {
  const hasNewlines = /[\r\n]/.test(raw);
  const rawParts = hasNewlines
    ? raw.split(/[\r\n;]+/)
    : raw.split(/;|,(?!\s*(?:llc|inc\.?|corp\.?|ltd\.?|lp|llp)\b)/i);

  const seen = new Set<string>();
  const accounts: string[] = [];
  for (const part of rawParts) {
    let cleaned = part.trim();
    cleaned = cleaned.replace(/\.{2,}$/, "").trim();
    cleaned = cleaned
      .replace(/,?\s+\b(llc|inc\.?|corp\.?|corporation|ltd\.?|limited|lp|llp)\b\.?$/i, "")
      .replace(/\s*,\s*/g, " ")
      .replace(/\s+/g, " ")
      .replace(/[;\s]+$/, "")
      .trim();
    if (!cleaned || JUNK_SUFFIX_ONLY.has(cleaned.toLowerCase())) continue;
    const key = cleaned.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      accounts.push(cleaned);
    }
    if (accounts.length >= 50) break;
  }
  return accounts;
}

export function NewScanForm({
  onSubmit,
  isSubmitting,
  health,
  preselectedAccounts,
  onClearPreselected,
}: NewScanFormProps) {
  const [pitchOrPain, setPitchOrPain] = useState("");
  const [accountsInput, setAccountsInput] = useState("");
  const [linkedAccountIds, setLinkedAccountIds] = useState<number[]>([]);
  const [territoryOrFocus, setTerritoryOrFocus] = useState("");
  const [selectedSources, setSelectedSources] = useState<SignalSource[]>(DEFAULT_SELECTED_SOURCES);
  const [maxPostsPerQuery, setMaxPostsPerQuery] = useState(15);
  const [maxAgeDays, setMaxAgeDays] = useState(90);
  const [includeComments, setIncludeComments] = useState(true);
  const [enrichWinners, setEnrichWinners] = useState(false);

  useEffect(() => {
    if (preselectedAccounts && preselectedAccounts.length > 0) {
      setAccountsInput(preselectedAccounts.map((a) => a.canonical_name).join("\n"));
      setLinkedAccountIds(preselectedAccounts.map((a) => a.id));
      const territories = Array.from(
        new Set(preselectedAccounts.map((a) => a.territory).filter(Boolean))
      );
      if (territories.length === 1 && territories[0]) {
        setTerritoryOrFocus(territories[0]);
      }
    }
  }, [preselectedAccounts]);

  const parsedAccounts = parseAccountList(accountsInput);
  const canSubmit =
    pitchOrPain.trim().length >= 5 && selectedSources.length > 0 && !isSubmitting;

  const toggleSource = (src: SignalSource) => {
    setSelectedSources((prev) =>
      prev.includes(src) ? prev.filter((s) => s !== src) : [...prev, src]
    );
  };

  const toggleAllSources = () => {
    if (selectedSources.length === SOURCE_OPTIONS.length) {
      setSelectedSources(DEFAULT_SELECTED_SOURCES);
    } else {
      setSelectedSources(SOURCE_OPTIONS.map((o) => o.key));
    }
  };

  const triggerScan = async (mock: boolean) => {
    if (!canSubmit) return;
    await onSubmit({
      pitch_or_pain: pitchOrPain.trim(),
      target_accounts: parsedAccounts.length > 0 ? parsedAccounts : undefined,
      account_ids: linkedAccountIds.length > 0 ? linkedAccountIds : undefined,
      territory_or_focus: territoryOrFocus.trim() || undefined,
      sources: selectedSources,
      max_posts_per_query: maxPostsPerQuery,
      max_age_days: maxAgeDays,
      include_comments: includeComments,
      enrich_winners: enrichWinners,
      mock,
    });
    if (linkedAccountIds.length > 0) {
      setLinkedAccountIds([]);
      onClearPreselected?.();
    }
  };

  const handleFormSubmit = (e: FormEvent) => {
    e.preventDefault();
    void triggerScan(true);
  };

  const loadSample = () => {
    setPitchOrPain(SAMPLE_PITCH);
    setAccountsInput(SAMPLE_BOOK);
    setTerritoryOrFocus(SAMPLE_TERRITORY);
    setSelectedSources(SOURCE_OPTIONS.map((o) => o.key));
    setMaxPostsPerQuery(15);
    setMaxAgeDays(90);
    setIncludeComments(true);
    setEnrichWinners(false);
  };

  return (
    <form
      onSubmit={handleFormSubmit}
      className="rounded-xl border border-slate-800 bg-slate-900/80 p-4 shadow-lg backdrop-blur"
    >
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Sparkles className="h-4 w-4 text-emerald-400" />
          <h2 className="text-sm font-semibold tracking-wide text-slate-100 uppercase">
            New Pain-First Scan
          </h2>
        </div>
        <button
          type="button"
          onClick={loadSample}
          className="text-xs font-medium text-emerald-400 hover:text-emerald-300 transition-colors"
        >
          Fill Sample (All 6)
        </button>
      </div>

      <div className="space-y-3">
        {/* 1. Primary Input: Pain / Pitch */}
        <div>
          <label className="mb-1 block text-xs font-medium text-slate-300">
            Product Pitch / Buyer Pain Point <span className="text-rose-400">*</span>
          </label>
          <textarea
            rows={3}
            value={pitchOrPain}
            onChange={(e) => setPitchOrPain(e.target.value)}
            placeholder="Describe the exact workflow pain your buyers vent about or evaluate tools for..."
            className="w-full resize-none rounded-lg border border-slate-700/80 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:border-emerald-500 focus:outline-none focus:ring-1 focus:ring-emerald-500"
            required
          />
        </div>

        {/* 2. Optional Book of Business (0-50 companies) */}
        <div>
          <div className="mb-1 flex items-center justify-between">
            <label className="text-xs font-medium text-slate-300">
              Target Accounts / Book of Business{" "}
              <span className="text-slate-500 font-normal">(optional, up to 50)</span>
            </label>
            <span className="text-[10px] text-slate-500">
              {parsedAccounts.length > 0
                ? `${parsedAccounts.length}/50 scoped (${Math.ceil(parsedAccounts.length / 5)} batch${
                    Math.ceil(parsedAccounts.length / 5) > 1 ? "es" : ""
                  })`
                : "Market-Wide"}
            </span>
          </div>
          <textarea
            rows={2}
            value={accountsInput}
            onChange={(e) => setAccountsInput(e.target.value)}
            placeholder="Paste CRM accounts (one per line or comma-separated): Academy Sports, H-E-B, Sysco, Dell..."
            className="w-full resize-none rounded-lg border border-slate-700/80 bg-slate-950 px-3 py-1.5 text-xs text-slate-200 placeholder-slate-500 focus:border-emerald-500 focus:outline-none focus:ring-1 focus:ring-emerald-500"
          />
        </div>

        {/* 3. Optional Territory / ICP Focus */}
        <div>
          <label className="mb-1 block text-xs font-medium text-slate-400">
            Territory / ICP Focus <span className="text-slate-600">(optional)</span>
          </label>
          <input
            type="text"
            value={territoryOrFocus}
            onChange={(e) => setTerritoryOrFocus(e.target.value)}
            placeholder="e.g. Texas, Texas Retail & Logistics, Mid-Market Manufacturing"
            className="w-full rounded-lg border border-slate-700/80 bg-slate-950 px-3 py-1.5 text-xs text-slate-200 placeholder-slate-600 focus:border-emerald-500 focus:outline-none"
          />
        </div>

        {/* 4. Multi-Source Selector */}
        <div>
          <div className="mb-1.5 flex items-center justify-between">
            <label className="text-xs font-medium text-slate-300">
              Signal Sources <span className="text-slate-500 font-normal">({selectedSources.length}/6)</span>
            </label>
            <button
              type="button"
              onClick={toggleAllSources}
              className="text-[10px] font-medium text-cyan-400 hover:text-cyan-300"
            >
              {selectedSources.length === SOURCE_OPTIONS.length ? "Reset Default (3)" : "Select All (6)"}
            </button>
          </div>
          <div className="grid grid-cols-2 gap-1.5 rounded-lg border border-slate-800/80 bg-slate-950/60 p-2">
            {SOURCE_OPTIONS.map((opt) => {
              const checked = selectedSources.includes(opt.key);
              const liveAvailable = health?.available_sources?.[opt.key] ?? true;
              return (
                <label
                  key={opt.key}
                  title={
                    liveAvailable
                      ? opt.hint
                      : `${opt.hint} — Live key unset (works in Mock Mode)`
                  }
                  className={`flex cursor-pointer items-center justify-between gap-1.5 rounded-md border px-2 py-1.5 text-[11px] transition-colors ${
                    checked
                      ? "border-emerald-500/40 bg-emerald-500/10 text-slate-100"
                      : "border-slate-800/70 bg-slate-900/40 text-slate-400 hover:text-slate-200"
                  }`}
                >
                  <span className="flex items-center gap-1.5 truncate">
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleSource(opt.key)}
                      className="h-3.5 w-3.5 rounded border-slate-700 bg-slate-900 accent-emerald-500"
                    />
                    <span className="truncate">{opt.label}</span>
                  </span>
                  {health && (
                    <span
                      className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                        liveAvailable ? "bg-emerald-400" : "bg-amber-400/70"
                      }`}
                    />
                  )}
                </label>
              );
            })}
          </div>
        </div>

        {/* 5. Compact Volume & Recency Controls */}
        <div className="grid grid-cols-2 gap-2">
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-400">Posts / Query</label>
            <select
              value={maxPostsPerQuery}
              onChange={(e) => setMaxPostsPerQuery(Number(e.target.value))}
              className="w-full rounded-lg border border-slate-700/80 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
            >
              <option value={10}>10 posts/query</option>
              <option value={15}>15 posts/query</option>
              <option value={25}>25 posts/query</option>
              <option value={40}>40 posts/query</option>
            </select>
          </div>

          <div>
            <label className="mb-1 block text-xs font-medium text-slate-400">Recency Window</label>
            <select
              value={maxAgeDays}
              onChange={(e) => setMaxAgeDays(Number(e.target.value))}
              className="w-full rounded-lg border border-slate-700/80 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
            >
              <option value={7}>Past 7 days</option>
              <option value={30}>Past 30 days</option>
              <option value={90}>Past 90 days</option>
              <option value={180}>Past 6 months</option>
            </select>
          </div>
        </div>

        {/* 6. LinkedIn Comments & Winner Enrichment Toggles */}
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-slate-950/60 px-2.5 py-2 text-[11px] text-slate-300">
          <label className="inline-flex cursor-pointer items-center gap-1.5">
            <input
              type="checkbox"
              checked={includeComments}
              onChange={(e) => setIncludeComments(e.target.checked)}
              className="h-3.5 w-3.5 rounded border-slate-700 bg-slate-900 accent-emerald-500"
            />
            <span>LinkedIn Comments</span>
          </label>

          <label
            className="inline-flex cursor-pointer items-center gap-1.5"
            title="Runs Apify profile scraper (~$0.004/winner) only on high-confidence (>=75%) LinkedIn authors"
          >
            <input
              type="checkbox"
              checked={enrichWinners}
              onChange={(e) => setEnrichWinners(e.target.checked)}
              className="h-3.5 w-3.5 rounded border-slate-700 bg-slate-900 accent-indigo-500"
            />
            <span>
              Enrich Winners <span className="text-slate-500">(+$0.004/lead)</span>
            </span>
          </label>
        </div>

        <div className="grid grid-cols-2 gap-2 pt-1">
          <button
            type="button"
            disabled={!canSubmit}
            onClick={() => void triggerScan(true)}
            className="flex items-center justify-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-2.5 text-xs font-semibold text-white shadow-sm hover:bg-emerald-500 disabled:cursor-not-allowed disabled:opacity-40 transition-colors"
          >
            <Play className="h-3.5 w-3.5" />
            Run Scan (Mock)
          </button>

          <button
            type="button"
            disabled={!canSubmit}
            onClick={() => void triggerScan(false)}
            title={
              health && !health.live_ready
                ? "Configure GEMINI_API_KEY and APIFY_API_TOKEN in .env for Live Mode"
                : "Query live multi-source collectors + Gemini scoring"
            }
            className="flex items-center justify-center gap-1.5 rounded-lg border border-indigo-500/60 bg-indigo-600/90 px-3 py-2.5 text-xs font-semibold text-white shadow-sm hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-40 transition-colors"
          >
            <Zap className="h-3.5 w-3.5" />
            Run Scan (Live)
          </button>
        </div>

        {health && (
          <div className="flex items-center justify-between rounded-lg border border-slate-800/80 bg-slate-950/70 px-2.5 py-1.5 text-[11px] text-slate-400">
            <span className="flex items-center gap-1.5">
              {health.live_ready ? (
                <span className="inline-block h-2 w-2 rounded-full bg-emerald-400" />
              ) : (
                <AlertTriangle className="h-3 w-3 text-amber-400" />
              )}
              {health.live_ready
                ? health.has_serper_key
                  ? "Live keys ready (All)"
                  : "Live ready (Serper unset)"
                : "Mock ready (Live keys unset)"}
            </span>
            <span className="text-slate-500">
              Budget: {health.remaining_live_scans_today}/{health.max_daily_live_scans} today
            </span>
          </div>
        )}
      </div>
    </form>
  );
}
