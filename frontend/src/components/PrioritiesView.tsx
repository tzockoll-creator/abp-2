import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  Award,
  FileText,
  Sliders,
  Plus,
  Trash2,
  AlertTriangle,
  TrendingUp,
  TrendingDown,
  Info,
  Camera,
  ChevronDown,
  ChevronUp,
} from "lucide-react";
import {
  createProductProfile,
  deleteProductProfile,
  fetchAccountPriorities,
  fetchProductProfiles,
} from "../api";
import type {
  AccountPrioritiesResponse,
  AccountPriorityItem,
  PriorityWeights,
  ProductProfile,
} from "../types";
import { AccountBriefModal } from "./AccountBriefModal";

const DEFAULT_WEIGHTS: PriorityWeights = {
  fit: 0.3,
  timing: 0.25,
  evidence: 0.3,
  access: 0.15,
  disqualifiers: 0.35,
};

function DimensionBar({
  label,
  score,
  colorClass,
  reasons,
}: {
  label: string;
  score: number;
  colorClass: string;
  reasons: string[];
}) {
  return (
    <div title={reasons.join(" · ")} className="space-y-1">
      <div className="flex items-center justify-between text-[11px]">
        <span className="text-slate-400">{label}</span>
        <span className="font-mono font-semibold text-slate-200">{score.toFixed(0)}</span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
        <div
          className={`h-full rounded-full ${colorClass}`}
          style={{ width: `${Math.max(0, Math.min(100, score))}%` }}
        />
      </div>
    </div>
  );
}

export function PrioritiesView() {
  const [profiles, setProfiles] = useState<ProductProfile[]>([]);
  const [selectedProfileId, setSelectedProfileId] = useState<number | null>(null);
  const [weights, setWeights] = useState<PriorityWeights>(DEFAULT_WEIGHTS);
  const [showWeights, setShowWeights] = useState(false);
  const [showProfileForm, setShowProfileForm] = useState(false);
  const [showInsufficient, setShowInsufficient] = useState(false);

  const [data, setData] = useState<AccountPrioritiesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [briefAccountId, setBriefAccountId] = useState<number | null>(null);

  // New Product Profile form fields
  const [pName, setPName] = useState("");
  const [pPitch, setPPitch] = useState("");
  const [pProblems, setPProblems] = useState("");
  const [pPersonas, setPPersonas] = useState("");
  const [pProofPoints, setPProofPoints] = useState("");
  const [pDisqualifiers, setPDisqualifiers] = useState("");

  const loadProfiles = useCallback(async () => {
    try {
      const list = await fetchProductProfiles();
      setProfiles(list);
    } catch {
      // ignore initial profile fetch error
    }
  }, []);

  const loadPriorities = useCallback(
    async (saveSnapshots = false) => {
      setLoading(true);
      setError(null);
      try {
        const res = await fetchAccountPriorities({
          productProfileId: selectedProfileId,
          weights,
          limit: 10,
          saveSnapshots,
        });
        setData(res);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to compute account priorities");
      } finally {
        setLoading(false);
      }
    },
    [selectedProfileId, weights]
  );

  useEffect(() => {
    void loadProfiles();
  }, [loadProfiles]);

  useEffect(() => {
    void loadPriorities(false);
  }, [loadPriorities]);

  const handleCreateProfile = async (e: FormEvent) => {
    e.preventDefault();
    if (!pName.trim() || !pPitch.trim()) return;
    const splitList = (raw: string) =>
      raw
        .split(/[\n,;]/)
        .map((s) => s.trim())
        .filter(Boolean);
    try {
      const created = await createProductProfile({
        name: pName.trim(),
        pitch_or_pain: pPitch.trim(),
        target_problems: splitList(pProblems),
        target_personas: splitList(pPersonas),
        approved_proof_points: splitList(pProofPoints),
        disqualifiers: splitList(pDisqualifiers),
      });
      setPName("");
      setPPitch("");
      setPProblems("");
      setPPersonas("");
      setPProofPoints("");
      setPDisqualifiers("");
      setShowProfileForm(false);
      await loadProfiles();
      setSelectedProfileId(created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save product profile");
    }
  };

  const handleDeleteProfile = async (id: number) => {
    try {
      await deleteProductProfile(id);
      if (selectedProfileId === id) setSelectedProfileId(null);
      await loadProfiles();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete profile");
    }
  };

  const renderPriorityCard = (item: AccountPriorityItem, rank?: number) => (
    <article
      key={item.account_id}
      className="rounded-xl border border-slate-800 bg-slate-900/80 p-4 shadow-lg transition-all hover:border-slate-700"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            {rank !== undefined && (
              <span className="rounded-md bg-emerald-500/20 px-2 py-0.5 font-mono text-xs font-bold text-emerald-300">
                #{rank}
              </span>
            )}
            <h3 className="text-sm font-bold text-white">{item.canonical_name}</h3>
            {item.domain && (
              <span className="text-[11px] text-cyan-300/90">{item.domain}</span>
            )}
            {item.territory && (
              <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                {item.territory}
              </span>
            )}
            {item.research_uncertainty.level !== "low" && (
              <span
                title={`Pending/failed sources: ${[
                  ...item.research_uncertainty.pending_sources,
                  ...item.research_uncertainty.failed_sources,
                ].join(", ")}`}
                className="inline-flex items-center gap-1 rounded border border-amber-500/30 bg-amber-950/40 px-1.5 py-0.5 text-[10px] text-amber-200"
              >
                <AlertTriangle className="h-3 w-3" />
                Uncertainty: {item.research_uncertainty.level} (
                {Math.round(item.research_uncertainty.coverage_ratio * 100)}% coverage)
              </span>
            )}
          </div>

          <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
            <span>
              <span className="font-mono text-slate-200">{item.independent_evidence_count}</span>{" "}
              independent evidence ({item.distinct_sources.join(", ") || "none"})
            </span>
            {item.explicit_evaluation_count > 0 && (
              <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                {item.explicit_evaluation_count} explicit eval
              </span>
            )}
            {item.contextual_activity_count > 0 && (
              <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 text-[10px] text-cyan-300">
                {item.contextual_activity_count} contextual
              </span>
            )}
            {item.syndicated_duplicates_collapsed > 0 && (
              <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-amber-300">
                {item.syndicated_duplicates_collapsed} syndicated collapsed
              </span>
            )}
          </div>
        </div>

        <div className="flex items-center gap-3">
          <div className="text-right">
            <div className="font-mono text-lg font-bold text-emerald-300">
              {item.priority_score.toFixed(1)}
            </div>
            <div className="flex items-center justify-end gap-1 text-[10px]">
              {item.delta_priority_score !== null && item.delta_priority_score !== undefined ? (
                <span
                  className={`inline-flex items-center gap-0.5 font-mono ${
                    item.delta_priority_score > 0
                      ? "text-emerald-400"
                      : item.delta_priority_score < 0
                      ? "text-rose-400"
                      : "text-slate-500"
                  }`}
                >
                  {item.delta_priority_score > 0 ? (
                    <TrendingUp className="h-3 w-3" />
                  ) : item.delta_priority_score < 0 ? (
                    <TrendingDown className="h-3 w-3" />
                  ) : null}
                  {item.delta_priority_score > 0 ? "+" : ""}
                  {item.delta_priority_score}
                </span>
              ) : (
                <span className="text-slate-500">Priority Index</span>
              )}
            </div>
          </div>

          <button
            type="button"
            onClick={() => setBriefAccountId(item.account_id)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25 transition-colors"
          >
            <FileText className="h-3.5 w-3.5" />
            Account Brief
          </button>
        </div>
      </div>

      {/* 5 Separate Dimension Bars */}
      <div className="mt-3.5 grid grid-cols-2 gap-3 border-t border-slate-800/80 pt-3 sm:grid-cols-5">
        <DimensionBar
          label="Fit"
          score={item.dimensions.fit.score}
          colorClass="bg-emerald-500"
          reasons={item.dimensions.fit.reasons}
        />
        <DimensionBar
          label="Timing"
          score={item.dimensions.timing.score}
          colorClass="bg-cyan-400"
          reasons={item.dimensions.timing.reasons}
        />
        <DimensionBar
          label="Evidence"
          score={item.dimensions.evidence.score}
          colorClass="bg-indigo-400"
          reasons={item.dimensions.evidence.reasons}
        />
        <DimensionBar
          label="Access"
          score={item.dimensions.access.score}
          colorClass="bg-purple-400"
          reasons={item.dimensions.access.reasons}
        />
        <DimensionBar
          label="Disqualifiers (-)"
          score={item.dimensions.disqualifiers.score}
          colorClass="bg-rose-500"
          reasons={item.dimensions.disqualifiers.reasons}
        />
      </div>

      {/* Explainable Reasons & Change Reasons */}
      {item.top_reasons.length > 0 && (
        <ul className="mt-3 space-y-0.5 text-[11px] text-slate-300">
          {item.top_reasons.slice(0, 4).map((r, i) => (
            <li key={i}>• {r}</li>
          ))}
        </ul>
      )}
      {item.change_reasons.length > 0 && (
        <div className="mt-2 text-[10px] text-slate-400">
          <span className="font-semibold text-slate-300">Change vs prior snapshot:</span>{" "}
          {item.change_reasons.join(" · ")}
        </div>
      )}
      {!item.recommended && item.insufficiency_reasons.length > 0 && (
        <div className="mt-2 rounded-md border border-amber-500/30 bg-amber-950/20 px-2.5 py-1.5 text-[11px] text-amber-200">
          Held back: {item.insufficiency_reasons.join("; ")}
        </div>
      )}
    </article>
  );

  return (
    <div className="space-y-4">
      {/* Header & Controls */}
      <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/80 p-4 shadow-lg">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Award className="h-4 w-4 text-emerald-400" />
            <h2 className="text-sm font-semibold text-white">
              Explainable Account Priorities
            </h2>
            {data && (
              <span className="rounded-full bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-emerald-300">
                {data.recommended_count} recommended / {data.total_accounts_evaluated} accounts
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select
              value={selectedProfileId ?? ""}
              onChange={(e) =>
                setSelectedProfileId(e.target.value ? Number(e.target.value) : null)
              }
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
            >
              <option value="">All Pitches (No Profile Filter)</option>
              {profiles.map((p) => (
                <option key={p.id} value={p.id}>
                  Profile: {p.name}
                </option>
              ))}
            </select>

            {selectedProfileId && (
              <button
                type="button"
                onClick={() => void handleDeleteProfile(selectedProfileId)}
                title="Delete selected profile"
                className="rounded-lg border border-slate-800 p-1.5 text-slate-400 hover:border-rose-500/40 hover:text-rose-300"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            )}

            <button
              type="button"
              onClick={() => setShowProfileForm((prev) => !prev)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
            >
              <Plus className="h-3.5 w-3.5 text-emerald-400" />
              New Profile
            </button>

            <button
              type="button"
              onClick={() => setShowWeights((prev) => !prev)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
            >
              <Sliders className="h-3.5 w-3.5 text-cyan-400" />
              Weights
            </button>

            <button
              type="button"
              disabled={loading}
              onClick={() => void loadPriorities(true)}
              title="Persist current priority scores so future runs show deltas over time"
              className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1.5 text-xs font-semibold text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-40"
            >
              <Camera className="h-3.5 w-3.5" />
              Save Snapshot
            </button>
          </div>
        </div>

        {/* Non-probability transparency disclaimer */}
        <div className="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-1.5 text-[11px] text-slate-400">
          <Info className="h-3.5 w-3.5 shrink-0 text-cyan-400" />
          <span>
            {data?.score_disclaimer ||
              "Rule-based Priority Index (0–100) using transparent weighted dimensions. Scores are NOT calibrated purchase probabilities."}
          </span>
        </div>

        {/* Configurable Weights Drawer */}
        {showWeights && (
          <div className="grid grid-cols-2 gap-3 rounded-lg border border-slate-800 bg-slate-950/70 p-3 sm:grid-cols-5">
            {(["fit", "timing", "evidence", "access", "disqualifiers"] as const).map((k) => (
              <div key={k} className="space-y-1">
                <div className="flex justify-between text-[11px] text-slate-300">
                  <span className="capitalize">{k}</span>
                  <span className="font-mono text-emerald-300">{weights[k].toFixed(2)}</span>
                </div>
                <input
                  type="range"
                  min={0}
                  max={1}
                  step={0.05}
                  value={weights[k]}
                  onChange={(e) =>
                    setWeights((prev) => ({ ...prev, [k]: Number(e.target.value) }))
                  }
                  className="h-1.5 w-full cursor-pointer accent-emerald-500"
                />
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Inline New Product Profile Form */}
      {showProfileForm && (
        <form
          onSubmit={(e) => void handleCreateProfile(e)}
          className="grid grid-cols-1 gap-3 rounded-xl border border-slate-800 bg-slate-900/90 p-4 sm:grid-cols-2"
        >
          <input
            required
            value={pName}
            onChange={(e) => setPName(e.target.value)}
            placeholder="Profile Name (e.g. Freight Invoice Automation) *"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <input
            required
            value={pPitch}
            onChange={(e) => setPPitch(e.target.value)}
            placeholder="Core Pitch / Use Case *"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <input
            value={pProblems}
            onChange={(e) => setPProblems(e.target.value)}
            placeholder="Target Problems (comma-separated)"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <input
            value={pPersonas}
            onChange={(e) => setPPersonas(e.target.value)}
            placeholder="Target Personas (e.g. VP Supply Chain, Controller)"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <input
            value={pProofPoints}
            onChange={(e) => setPProofPoints(e.target.value)}
            placeholder="Approved Proof Points (comma-separated)"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <input
            value={pDisqualifiers}
            onChange={(e) => setPDisqualifiers(e.target.value)}
            placeholder="Disqualifying Conditions (e.g. agency, consulting, <50 employees)"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <div className="flex justify-end gap-2 sm:col-span-2">
            <button
              type="button"
              onClick={() => setShowProfileForm(false)}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300"
            >
              Cancel
            </button>
            <button
              type="submit"
              className="rounded-lg bg-emerald-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-emerald-400"
            >
              Save Product Profile
            </button>
          </div>
        </form>
      )}

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-4 py-2.5 text-xs text-rose-200">
          {error}
        </div>
      )}

      {/* Recommended Top Priorities */}
      {data && data.recommended.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/40 px-6 py-12 text-center">
          <Award className="mx-auto mb-2.5 h-8 w-8 text-slate-600" />
          <h3 className="text-sm font-semibold text-slate-300">
            No accounts meet the evidence threshold yet
          </h3>
          <p className="mx-auto mt-1 max-w-md text-xs text-slate-500">
            Signal-watch returns fewer recommendations rather than padding the list with weak or
            uncorroborated guesses. Import accounts in Book of Business and run multi-source research.
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          {(data?.recommended || []).map((item, idx) => renderPriorityCard(item, idx + 1))}
        </div>
      )}

      {/* Insufficient Evidence / Incomplete Research Drawer */}
      {data && data.insufficient_evidence.length > 0 && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-3.5">
          <button
            type="button"
            onClick={() => setShowInsufficient((prev) => !prev)}
            className="flex w-full items-center justify-between text-xs font-semibold text-slate-300 hover:text-white"
          >
            <span>
              Insufficient Evidence / Needs More Research ({data.insufficient_evidence.length} accounts)
            </span>
            {showInsufficient ? (
              <ChevronUp className="h-4 w-4" />
            ) : (
              <ChevronDown className="h-4 w-4" />
            )}
          </button>
          {showInsufficient && (
            <div className="mt-3 space-y-3">
              {data.insufficient_evidence.map((item) => renderPriorityCard(item))}
            </div>
          )}
        </div>
      )}

      {briefAccountId !== null && (
        <AccountBriefModal
          accountId={briefAccountId}
          productProfileId={selectedProfileId}
          onClose={() => setBriefAccountId(null)}
        />
      )}
    </div>
  );
}
