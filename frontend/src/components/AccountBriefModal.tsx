import { useCallback, useEffect, useState } from "react";
import {
  X,
  ExternalLink,
  AlertTriangle,
  HelpCircle,
  Sparkles,
  ShieldCheck,
  Clock,
  ArrowRightCircle,
  Loader2,
  Users,
  UserPlus,
  Search,
  CheckCircle2,
  Mail,
} from "lucide-react";
import {
  addManualStakeholder,
  discoverBuyingCommittee,
  fetchAccountBrief,
} from "../api";
import type {
  AccountBriefResponse,
  BuyingCommitteeRole,
  EvidenceRelationship,
} from "../types";

interface AccountBriefModalProps {
  accountId: number;
  productProfileId?: number | null;
  onClose: () => void;
}

const RELATIONSHIP_BADGE_STYLES: Record<EvidenceRelationship, string> = {
  expressed_pain: "border-emerald-500/40 bg-emerald-500/15 text-emerald-200",
  relationship_route: "border-violet-500/40 bg-violet-500/15 text-violet-200",
  likely_owner: "border-cyan-500/40 bg-cyan-500/15 text-cyan-200",
  unknown: "border-slate-700 bg-slate-800 text-slate-300",
};

const VERIF_BADGE_STYLES: Record<string, string> = {
  verified: "border-emerald-500/40 bg-emerald-950/60 text-emerald-300",
  sourced_unverified: "border-cyan-500/30 bg-cyan-950/50 text-cyan-200",
  inferred: "border-amber-500/40 bg-amber-950/50 text-amber-200",
  unverified: "border-rose-500/40 bg-rose-950/50 text-rose-200",
};

export function AccountBriefModal({
  accountId,
  productProfileId,
  onClose,
}: AccountBriefModalProps) {
  const [brief, setBrief] = useState<AccountBriefResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Phase 4 Buying Committee state
  const [discovering, setDiscovering] = useState(false);
  const [discoverNotice, setDiscoverNotice] = useState<string | null>(null);
  const [discoverWarnings, setDiscoverWarnings] = useState<string[]>([]);
  const [verifyAffiliation, setVerifyAffiliation] = useState(false);

  // Manual warm intro / stakeholder form
  const [showAddForm, setShowAddForm] = useState(false);
  const [savingManual, setSavingManual] = useState(false);
  const [manualName, setManualName] = useState("");
  const [manualTitle, setManualTitle] = useState("");
  const [manualRole, setManualRole] = useState<BuyingCommitteeRole>("functional_owner");
  const [manualRel, setManualRel] = useState<EvidenceRelationship>("relationship_route");
  const [manualLinkedin, setManualLinkedin] = useState("");
  const [manualIntroNotes, setManualIntroNotes] = useState("");

  const loadBrief = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchAccountBrief(accountId, productProfileId);
      setBrief(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load account brief");
    } finally {
      setLoading(false);
    }
  }, [accountId, productProfileId]);

  useEffect(() => {
    loadBrief();
  }, [loadBrief]);

  const handleDiscoverStakeholders = async (mock: boolean) => {
    setDiscovering(true);
    setDiscoverNotice(null);
    setDiscoverWarnings([]);
    setError(null);
    try {
      const res = await discoverBuyingCommittee(accountId, {
        product_profile_id: productProfileId ?? undefined,
        mock,
        verify_affiliation: mock ? false : verifyAffiliation,
        max_stakeholders: 4,
        max_budget_usd: mock ? 0.0 : 0.15,
        depth: "standard",
      });
      setDiscoverNotice(
        `Discovery complete (${res.mode}): ${res.newly_persisted_count} stakeholder(s) updated · ` +
          `${res.provider_requests} provider request(s) · est. $${res.estimated_cost_usd.toFixed(3)}`
      );
      setDiscoverWarnings(res.warnings || []);
      await loadBrief();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Stakeholder discovery failed");
    } finally {
      setDiscovering(false);
    }
  };

  const handleAddManualStakeholder = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!manualName.trim() || !manualTitle.trim()) return;
    setSavingManual(true);
    setError(null);
    try {
      await addManualStakeholder(accountId, {
        full_name: manualName.trim(),
        title: manualTitle.trim(),
        buying_role: manualRole,
        evidence_relationship: manualRel,
        linkedin_url: manualLinkedin.trim() || undefined,
        intro_route_notes: manualIntroNotes.trim() || undefined,
        affiliation_verification_status: "verified",
        identity_source: "manual_crm_entry",
      });
      setManualName("");
      setManualTitle("");
      setManualLinkedin("");
      setManualIntroNotes("");
      setShowAddForm(false);
      setDiscoverNotice("Recorded stakeholder / warm intro route.");
      await loadBrief();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to add stakeholder");
    } finally {
      setSavingManual(false);
    }
  };

  const committee = brief?.buying_committee;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm">
      <div className="flex max-h-[92vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-slate-800 bg-slate-900 shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
          <div>
            <h2 className="text-base font-bold text-white">
              {brief ? `${brief.account.canonical_name} — Sourced Account Brief` : "Account Brief"}
            </h2>
            {brief && (
              <p className="text-[11px] text-slate-400">
                {brief.priority.score_label} · Priority Index{" "}
                <span className="font-mono font-bold text-emerald-300">
                  {brief.priority.priority_score}
                </span>
                {" · "}Access{" "}
                <span className="font-mono font-semibold text-cyan-300">
                  {brief.priority.dimensions.access.score}
                </span>
                {brief.product_profile && ` · Profile: ${brief.product_profile.name}`}
              </p>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 space-y-5 overflow-y-auto p-5 text-xs">
          {loading && !brief && (
            <div className="flex items-center justify-center gap-2 py-12 text-slate-400">
              <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
              Building sourced brief...
            </div>
          )}

          {error && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 p-3 text-rose-200">
              {error}
            </div>
          )}

          {brief && (
            <>
              {/* Recommended Next Action */}
              <div className="rounded-xl border border-emerald-500/30 bg-emerald-950/25 p-3.5">
                <div className="flex items-center gap-1.5 font-semibold text-emerald-300">
                  <ArrowRightCircle className="h-4 w-4" />
                  Recommended Next Action
                </div>
                <p className="mt-1 text-slate-100">{brief.recommended_next_action}</p>
              </div>

              {/* Phase 4: Buying Committee & Contact Coverage */}
              <section className="space-y-2.5 rounded-xl border border-cyan-500/25 bg-slate-950/75 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-cyan-300">
                      <Users className="h-3.5 w-3.5" />
                      Buying Committee & Contact Coverage
                    </h3>
                    <p className="mt-0.5 text-[11px] text-slate-400">
                      {committee?.coverage_summary ?? "No stakeholders identified yet."}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={discovering}
                      onClick={() => handleDiscoverStakeholders(true)}
                      className="inline-flex items-center gap-1 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1.5 text-[11px] font-semibold text-cyan-200 hover:bg-cyan-500/25 disabled:opacity-50"
                    >
                      {discovering ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <Search className="h-3 w-3" />
                      )}
                      Discover (Mock · $0)
                    </button>
                    <button
                      type="button"
                      disabled={discovering}
                      onClick={() => handleDiscoverStakeholders(false)}
                      className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1.5 text-[11px] font-semibold text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-50"
                      title="Runs bounded Serper public web search (and optional Apify affiliation check) capped at $0.15"
                    >
                      Discover Live (≤$0.15)
                    </button>
                    <button
                      type="button"
                      onClick={() => setShowAddForm((v) => !v)}
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-[11px] font-medium text-slate-200 hover:border-slate-600"
                    >
                      <UserPlus className="h-3 w-3" />
                      Add Intro Route
                    </button>
                  </div>
                </div>

                <label className="flex items-center gap-2 text-[11px] text-slate-400">
                  <input
                    type="checkbox"
                    checked={verifyAffiliation}
                    onChange={(e) => setVerifyAffiliation(e.target.checked)}
                    className="h-3.5 w-3.5 rounded border-slate-700 bg-slate-900 text-emerald-500"
                  />
                  Verify live LinkedIn affiliation via Apify (~$0.004/profile when running Live discovery)
                </label>

                {discoverNotice && (
                  <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/30 px-3 py-2 text-[11px] text-emerald-200">
                    {discoverNotice}
                  </div>
                )}
                {discoverWarnings.length > 0 && (
                  <div className="rounded-lg border border-amber-500/30 bg-amber-950/25 px-3 py-2 text-[11px] text-amber-200">
                    {discoverWarnings.map((w, i) => (
                      <div key={i}>• {w}</div>
                    ))}
                  </div>
                )}

                {showAddForm && (
                  <form
                    onSubmit={handleAddManualStakeholder}
                    className="space-y-2.5 rounded-lg border border-slate-800 bg-slate-900/90 p-3"
                  >
                    <div className="text-[11px] font-semibold text-slate-200">
                      Record Known Stakeholder or Warm Intro Route
                    </div>
                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                      <input
                        type="text"
                        required
                        placeholder="Full name (e.g. Jordan Lee)"
                        value={manualName}
                        onChange={(e) => setManualName(e.target.value)}
                        className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white placeholder-slate-500"
                      />
                      <input
                        type="text"
                        required
                        placeholder="Title (e.g. VP Supply Chain)"
                        value={manualTitle}
                        onChange={(e) => setManualTitle(e.target.value)}
                        className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white placeholder-slate-500"
                      />
                      <select
                        value={manualRole}
                        onChange={(e) => setManualRole(e.target.value as BuyingCommitteeRole)}
                        className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
                      >
                        <option value="functional_owner">Functional Owner</option>
                        <option value="potential_champion">Potential Champion</option>
                        <option value="economic_buyer">Economic Buyer</option>
                        <option value="technical_evaluator">Technical Evaluator</option>
                        <option value="other_stakeholder">Other Stakeholder</option>
                      </select>
                      <select
                        value={manualRel}
                        onChange={(e) => setManualRel(e.target.value as EvidenceRelationship)}
                        className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
                      >
                        <option value="relationship_route">Warm Route / Existing Relationship</option>
                        <option value="likely_owner">Likely Owner</option>
                        <option value="expressed_pain">Expressed Pain Directly</option>
                      </select>
                      <input
                        type="url"
                        placeholder="LinkedIn URL (optional)"
                        value={manualLinkedin}
                        onChange={(e) => setManualLinkedin(e.target.value)}
                        className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white placeholder-slate-500"
                      />
                      <input
                        type="text"
                        placeholder="Intro route notes (e.g. Met via advisor Sarah K.)"
                        value={manualIntroNotes}
                        onChange={(e) => setManualIntroNotes(e.target.value)}
                        className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white placeholder-slate-500"
                      />
                    </div>
                    <div className="flex justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => setShowAddForm(false)}
                        className="rounded-md px-2.5 py-1 text-[11px] text-slate-400 hover:text-white"
                      >
                        Cancel
                      </button>
                      <button
                        type="submit"
                        disabled={savingManual}
                        className="rounded-md bg-emerald-600 px-3 py-1 text-[11px] font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
                      >
                        {savingManual ? "Saving..." : "Save Stakeholder"}
                      </button>
                    </div>
                  </form>
                )}

                {/* Stakeholder Cards */}
                {committee && committee.stakeholders.length > 0 ? (
                  <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                    {committee.stakeholders.map((st) => (
                      <div
                        key={`${st.person_id}-${st.affiliation_id}`}
                        className="rounded-lg border border-slate-800 bg-slate-900/80 p-3"
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <div className="font-semibold text-white">{st.full_name}</div>
                            <div className="text-[11px] text-slate-300">{st.title}</div>
                          </div>
                          <span className="shrink-0 rounded border border-slate-700 bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-slate-200">
                            {st.buying_role_label}
                          </span>
                        </div>

                        <div className="mt-2 flex flex-wrap items-center gap-1.5">
                          <span
                            className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                              RELATIONSHIP_BADGE_STYLES[st.evidence_relationship] ||
                              RELATIONSHIP_BADGE_STYLES.unknown
                            }`}
                          >
                            {st.evidence_relationship_label}
                          </span>
                          <span
                            className={`inline-flex items-center gap-0.5 rounded border px-1.5 py-0.5 text-[10px] ${
                              VERIF_BADGE_STYLES[st.affiliation_verification_status] ||
                              VERIF_BADGE_STYLES.inferred
                            }`}
                          >
                            {st.affiliation_verification_status === "verified" && (
                              <CheckCircle2 className="h-2.5 w-2.5" />
                            )}
                            Affiliation: {st.affiliation_verification_status}
                            {st.verified_at ? ` (${st.verified_at.slice(0, 10)})` : ""}
                          </span>
                        </div>

                        {st.supporting_evidence_ids.length > 0 && (
                          <div className="mt-1.5 font-mono text-[10px] text-emerald-300">
                            Authored Ev #{st.supporting_evidence_ids.join(", #")}
                          </div>
                        )}

                        {st.intro_route_notes && (
                          <div className="mt-1.5 text-[11px] text-violet-200">
                            Intro route: {st.intro_route_notes}
                          </div>
                        )}

                        {st.uncertainty_notes && (
                          <div className="mt-1.5 rounded bg-amber-950/35 px-2 py-1 text-[10px] text-amber-200">
                            ⚠ {st.uncertainty_notes}
                          </div>
                        )}

                        <div className="mt-2 flex flex-wrap items-center gap-2 text-[10px] text-slate-400">
                          {st.linkedin_url && (
                            <a
                              href={st.linkedin_url}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 text-cyan-400 hover:text-cyan-300"
                            >
                              LinkedIn <ExternalLink className="h-2.5 w-2.5" />
                            </a>
                          )}
                          {st.email && (
                            <span className="inline-flex items-center gap-1 text-slate-300">
                              <Mail className="h-2.5 w-2.5" />
                              {st.email} ({st.email_verification_status})
                            </span>
                          )}
                          {st.identity_sources.length > 0 && (
                            <span className="truncate text-slate-500">
                              Sources: {st.identity_sources.length}
                            </span>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="rounded-lg border border-dashed border-slate-800 p-3 text-slate-400">
                    No supported stakeholders stored yet. Click <strong>Discover (Mock · $0)</strong> or{" "}
                    <strong>Discover Live</strong> to research likely role owners from public sources.
                  </div>
                )}

                {/* Explicit Missing Roles (Research Gaps) */}
                {committee && committee.missing_roles.length > 0 && (
                  <div className="rounded-lg border border-amber-500/30 bg-amber-950/15 p-3">
                    <div className="text-[11px] font-semibold text-amber-200">
                      Missing Roles (Research Gaps — {committee.missing_roles.length})
                    </div>
                    <ul className="mt-1 space-y-1 text-[11px] text-slate-300">
                      {committee.missing_roles.map((gap) => (
                        <li key={gap.role}>
                          <span className="font-semibold text-amber-100">{gap.label}:</span>{" "}
                          {gap.reason}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {committee?.last_research_run && (
                  <div className="text-[10px] text-slate-500">
                    Last discovery run ({committee.last_research_run.mode}, depth:{" "}
                    {committee.last_research_run.depth}) on{" "}
                    {committee.last_research_run.created_at.slice(0, 10)} · adapters:{" "}
                    {committee.last_research_run.adapters_used.join(", ")} · requests:{" "}
                    {committee.last_research_run.provider_requests} · est. cost $
                    {committee.last_research_run.estimated_cost_usd.toFixed(3)}
                  </div>
                )}
              </section>

              {/* 1. Company Overview & Fit */}
              <section className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Company Overview & Why It Fits
                </h3>
                <ul className="space-y-1.5 rounded-xl border border-slate-800 bg-slate-950/60 p-3.5">
                  {brief.company_overview_and_fit.map((fact, idx) => (
                    <li
                      key={idx}
                      className="flex flex-wrap items-baseline justify-between gap-2 text-slate-200"
                    >
                      <span>• {fact.statement}</span>
                      <span className="font-mono text-[10px] text-slate-500">
                        {fact.evidence_ids.length > 0
                          ? `Ev #${fact.evidence_ids.join(", #")}`
                          : fact.source_type}
                      </span>
                    </li>
                  ))}
                </ul>
              </section>

              {/* 2. Initiative / Problem Hypotheses (Visibly Labeled) */}
              <section className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Initiative & Problem Hypotheses
                </h3>
                <div className="space-y-2">
                  {brief.initiative_hypotheses.map((hyp, idx) => (
                    <div
                      key={idx}
                      className="rounded-xl border border-amber-500/30 bg-amber-950/15 p-3.5"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="rounded border border-amber-400/50 bg-amber-500/20 px-1.5 py-0.5 font-mono text-[10px] font-bold uppercase text-amber-200">
                          {hyp.label}
                        </span>
                        <span className="font-semibold text-slate-100">{hyp.title}</span>
                        <span className="rounded bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-400">
                          {hyp.signal_class.replace("_", " ")}
                        </span>
                      </div>
                      <p className="mt-1.5 text-slate-300">{hyp.hypothesis}</p>
                      {hyp.supporting_evidence_ids.length > 0 && (
                        <div className="mt-1.5 font-mono text-[10px] text-cyan-300">
                          Traceable evidence:{" "}
                          {hyp.supporting_evidence_ids.map((id) => `#${id}`).join(", ")}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </section>

              {/* 3. Why Now */}
              {brief.why_now.length > 0 && (
                <section className="space-y-2">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Why Now (Freshness-Weighted Triggers)
                  </h3>
                  <div className="space-y-1.5">
                    {brief.why_now.map((item) => (
                      <div
                        key={item.evidence_id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-mono text-[10px] text-cyan-300">
                              Ev #{item.evidence_id}
                            </span>
                            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                              {item.source}
                            </span>
                            <span className="rounded border border-slate-700 px-1.5 py-0.5 text-[10px] text-slate-400">
                              {item.signal_class.replace("_", " ")}
                            </span>
                            <span className="inline-flex items-center gap-1 text-[10px] text-slate-400">
                              <Clock className="h-3 w-3" />
                              {item.age_days != null ? `${item.age_days}d ago` : "Date unverified"}{" "}
                              (decay {item.recency_weight}x)
                            </span>
                          </div>
                          <p className="mt-1 text-slate-200">{item.statement}</p>
                        </div>
                        {item.source_url && (
                          <a
                            href={item.source_url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 text-[11px] font-medium text-cyan-400 hover:text-cyan-300"
                          >
                            Source <ExternalLink className="h-3 w-3" />
                          </a>
                        )}
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {/* 4. Supporting Evidence */}
              <section className="space-y-2">
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Supporting Evidence ({brief.supporting_evidence.length} independent)
                  </h3>
                  {brief.syndicated_duplicates_collapsed > 0 && (
                    <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] text-amber-300">
                      {brief.syndicated_duplicates_collapsed} syndicated reprint(s) collapsed
                    </span>
                  )}
                </div>
                {brief.supporting_evidence.length === 0 ? (
                  <p className="rounded-lg border border-dashed border-slate-800 p-3 text-slate-500">
                    No relevant supporting evidence stored yet.
                  </p>
                ) : (
                  <div className="space-y-2">
                    {brief.supporting_evidence.map((ev) => (
                      <div
                        key={ev.evidence_id}
                        className="rounded-lg border border-slate-800 bg-slate-950/70 p-3"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-mono font-semibold text-cyan-300">
                              Ev #{ev.evidence_id}
                            </span>
                            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-300">
                              {ev.source}
                            </span>
                            {ev.quote_verified && (
                              <span className="inline-flex items-center gap-0.5 text-emerald-400">
                                <ShieldCheck className="h-3 w-3" />
                                Verbatim
                              </span>
                            )}
                            {ev.syndicated_copies_collapsed > 0 && (
                              <span className="text-amber-300">
                                +{ev.syndicated_copies_collapsed} syndicated copy collapsed
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-2 text-slate-400">
                            <span>
                              {ev.published_at ? ev.published_at.slice(0, 10) : "Date unverified"}
                            </span>
                            <a
                              href={ev.source_url}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 text-cyan-400 hover:text-cyan-300"
                            >
                              Link <ExternalLink className="h-3 w-3" />
                            </a>
                          </div>
                        </div>
                        <blockquote className="mt-1.5 border-l-2 border-emerald-500/60 pl-2.5 text-slate-200">
                          “{ev.quote}”
                        </blockquote>
                      </div>
                    ))}
                  </div>
                )}
              </section>

              {/* 5. Contrary Evidence & Explicit Unknowns */}
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <section className="space-y-2">
                  <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-rose-300">
                    <AlertTriangle className="h-3.5 w-3.5" />
                    Contrary Evidence & Disqualifiers
                  </h3>
                  <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
                    {brief.contrary_evidence.length === 0 ? (
                      <p className="text-slate-500">No contrary evidence or disqualifiers recorded.</p>
                    ) : (
                      <ul className="space-y-1.5 text-rose-200/90">
                        {brief.contrary_evidence.map((c, idx) => (
                          <li key={idx}>• {c.statement}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                </section>

                <section className="space-y-2">
                  <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-amber-300">
                    <HelpCircle className="h-3.5 w-3.5" />
                    Explicit Unknowns
                  </h3>
                  <div className="space-y-1.5 rounded-xl border border-amber-500/30 bg-amber-950/15 p-3">
                    {brief.unknowns.map((u, idx) => (
                      <div key={idx}>
                        <span className="font-semibold text-amber-200">{u.topic}:</span>{" "}
                        <span className="text-slate-300">{u.detail}</span>
                      </div>
                    ))}
                  </div>
                </section>
              </div>

              {/* 6. Suggested Discovery Questions */}
              <section className="space-y-2">
                <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-cyan-300">
                  <Sparkles className="h-3.5 w-3.5" />
                  Suggested Discovery Questions
                </h3>
                <ul className="space-y-1.5 rounded-xl border border-slate-800 bg-slate-950/60 p-3.5 text-slate-200">
                  {brief.suggested_discovery_questions.map((q, idx) => (
                    <li key={idx}>
                      {idx + 1}. {q}
                    </li>
                  ))}
                </ul>
              </section>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
