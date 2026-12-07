import { useEffect, useState } from "react";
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
} from "lucide-react";
import { fetchAccountBrief } from "../api";
import type { AccountBriefResponse } from "../types";

interface AccountBriefModalProps {
  accountId: number;
  productProfileId?: number | null;
  onClose: () => void;
}

export function AccountBriefModal({
  accountId,
  productProfileId,
  onClose,
}: AccountBriefModalProps) {
  const [brief, setBrief] = useState<AccountBriefResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    fetchAccountBrief(accountId, productProfileId)
      .then((res) => {
        if (active) setBrief(res);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Failed to load account brief");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [accountId, productProfileId]);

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
          {loading && (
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

              {/* 1. Company Overview & Fit */}
              <section className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Company Overview & Why It Fits
                </h3>
                <ul className="space-y-1.5 rounded-xl border border-slate-800 bg-slate-950/60 p-3.5">
                  {brief.company_overview_and_fit.map((fact, idx) => (
                    <li key={idx} className="flex flex-wrap items-baseline justify-between gap-2 text-slate-200">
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
                          Traceable evidence: {hyp.supporting_evidence_ids.map((id) => `#${id}`).join(", ")}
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
                              {item.age_days != null ? `${item.age_days}d ago` : "Date unverified"} (decay{" "}
                              {item.recency_weight}x)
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
                            <span>{ev.published_at ? ev.published_at.slice(0, 10) : "Date unverified"}</span>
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
