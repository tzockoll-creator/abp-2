import { useState } from "react";
import {
  Check,
  Copy,
  ExternalLink,
  MessageSquare,
  FileText,
  ChevronDown,
  ChevronUp,
  ShieldCheck,
  CheckCheck,
  X,
  BookmarkPlus,
  RotateCcw,
  MapPin,
  UserCheck,
  Briefcase,
  Newspaper,
  Landmark,
  Video,
  Code2,
  Send,
} from "lucide-react";
import type {
  AuthorRoleFit,
  DismissReason,
  SignalItem,
  SignalStatus,
} from "../types";

export const DISMISS_REASONS: DismissReason[] = [
  "Off-target company",
  "Generic fluff",
  "Wrong persona",
  "Bad outreach angle",
  "Other",
];

interface SignalCardProps {
  signal: SignalItem;
  onStatusUpdate: (
    signalId: number,
    status: SignalStatus,
    dismissReason?: DismissReason | null
  ) => Promise<void>;
  compact?: boolean;
}

function formatRelativeAge(isoDate?: string | null): string {
  if (!isoDate) return "Recent";
  const dt = new Date(isoDate);
  if (Number.isNaN(dt.getTime())) return "Recent";
  const diffMs = Date.now() - dt.getTime();
  const days = Math.max(0, Math.floor(diffMs / (1000 * 60 * 60 * 24)));
  if (days === 0) return "Today";
  if (days === 1) return "1d ago";
  if (days < 14) return `${days}d ago`;
  const weeks = Math.floor(days / 7);
  if (weeks < 8) return `${weeks}w ago`;
  const months = Math.floor(days / 30);
  return `${months}mo ago`;
}

function getConfidenceStyle(conf: number): string {
  if (conf >= 0.85) {
    return "bg-emerald-500/20 text-emerald-300 border-emerald-500/40";
  }
  if (conf >= 0.7) {
    return "bg-cyan-500/20 text-cyan-300 border-cyan-500/40";
  }
  if (conf >= 0.45) {
    return "bg-amber-500/20 text-amber-300 border-amber-500/40";
  }
  return "bg-slate-800 text-slate-400 border-slate-700";
}

function getRoleFitStyle(fit?: AuthorRoleFit): string {
  switch (fit) {
    case "Decision Maker":
      return "bg-emerald-500/15 text-emerald-300 border-emerald-500/30";
    case "Champion":
      return "bg-cyan-500/15 text-cyan-300 border-cyan-500/30";
    case "Practitioner":
      return "bg-indigo-500/15 text-indigo-300 border-indigo-500/30";
    case "Vendor/Agency":
      return "bg-rose-500/15 text-rose-300 border-rose-500/30";
    default:
      return "bg-slate-800 text-slate-400 border-slate-700";
  }
}

export function getSourceBadgeMeta(signal: Pick<SignalItem, "source" | "activity_type">): {
  label: string;
  className: string;
} {
  if (signal.source === "jobs" || signal.activity_type === "job_posting") {
    return {
      label: "ATS Job",
      className: "border-amber-500/30 bg-amber-500/15 text-amber-300",
    };
  }
  if (signal.source === "news_blogs") {
    return signal.activity_type === "blog"
      ? {
          label: "Eng Blog",
          className: "border-purple-500/30 bg-purple-500/15 text-purple-300",
        }
      : {
          label: "Exec News",
          className: "border-sky-500/30 bg-sky-500/15 text-sky-300",
        };
  }
  if (signal.source === "sec_edgar") {
    return signal.activity_type === "earnings_call"
      ? {
          label: "Earnings Call",
          className: "border-teal-500/30 bg-teal-500/15 text-teal-300",
        }
      : {
          label: "SEC Filing",
          className: "border-emerald-500/30 bg-emerald-500/15 text-emerald-300",
        };
  }
  if (signal.source === "talks" || signal.activity_type === "talk") {
    return {
      label: "Talk / YouTube",
      className: "border-pink-500/30 bg-pink-500/15 text-pink-300",
    };
  }
  if (signal.source === "github" || signal.activity_type === "github_repo") {
    return {
      label: "GitHub",
      className: "border-slate-500/40 bg-slate-700/40 text-slate-200",
    };
  }
  return {
    label: signal.activity_type === "comment" ? "LinkedIn Comment" : "LinkedIn Post",
    className: "border-blue-500/30 bg-blue-500/15 text-blue-300",
  };
}

function SourceIcon({ source, activityType }: { source: string; activityType: string }) {
  if (source === "jobs") return <Briefcase className="h-3 w-3" />;
  if (source === "news_blogs") return <Newspaper className="h-3 w-3" />;
  if (source === "sec_edgar") return <Landmark className="h-3 w-3" />;
  if (source === "talks") return <Video className="h-3 w-3" />;
  if (source === "github") return <Code2 className="h-3 w-3" />;
  return activityType === "comment" ? (
    <MessageSquare className="h-3 w-3" />
  ) : (
    <FileText className="h-3 w-3" />
  );
}

export function SignalCard({ signal, onStatusUpdate, compact = false }: SignalCardProps) {
  const [showParentPost, setShowParentPost] = useState(false);
  const [showFullText, setShowFullText] = useState(false);
  const [activeCopyTab, setActiveCopyTab] = useState<"email" | "linkedin">("email");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [updating, setUpdating] = useState(false);
  const [showDismissMenu, setShowDismissMenu] = useState(false);

  const copyText = async (text: string, key: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      setTimeout(() => setCopiedKey(null), 1800);
    } catch {
      // ignore clipboard errors in restricted frames
    }
  };

  const handleStatusClick = async (
    nextStatus: SignalStatus,
    reason?: DismissReason | null
  ) => {
    setUpdating(true);
    setShowDismissMenu(false);
    try {
      await onStatusUpdate(signal.id, nextStatus, reason);
    } finally {
      setUpdating(false);
    }
  };

  const activeOutreachText =
    activeCopyTab === "email" ? signal.suggested_angle : signal.linkedin_note;
  const companyBadge = signal.contact_company || signal.account_name;
  const sourceBadge = getSourceBadgeMeta(signal);
  const isAccountScope = signal.scope === "account";

  return (
    <article
      className={`rounded-xl border border-slate-800 bg-slate-900/85 ${
        compact ? "p-3.5" : "p-5"
      } shadow-lg transition-all hover:border-slate-700`}
    >
      {/* Top Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          {!compact && (
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-md border border-indigo-500/30 bg-indigo-500/15 px-2 py-0.5 text-xs font-semibold text-indigo-300">
                {companyBadge}
              </span>
              {isAccountScope ? (
                <span className="text-sm font-semibold text-slate-100">
                  {signal.item_title || `${companyBadge} Account Trigger`}
                </span>
              ) : (
                <>
                  {signal.contact_linkedin_url ? (
                    <a
                      href={signal.contact_linkedin_url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-base font-semibold text-slate-100 hover:text-emerald-300 transition-colors"
                    >
                      {signal.contact_name}
                    </a>
                  ) : (
                    <span className="text-base font-semibold text-slate-100">
                      {signal.contact_name || "Speaker"}
                    </span>
                  )}
                  {signal.contact_title && (
                    <span className="text-xs text-slate-400">· {signal.contact_title}</span>
                  )}
                </>
              )}
            </div>
          )}

          {compact && signal.item_title && (
            <div className="mb-1 text-xs font-semibold text-slate-200">{signal.item_title}</div>
          )}

          <div className={`${compact ? "" : "mt-1.5"} flex flex-wrap items-center gap-2 text-xs text-slate-400`}>
            <span
              className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-medium ${sourceBadge.className}`}
            >
              <SourceIcon source={signal.source} activityType={signal.activity_type} />
              {sourceBadge.label}
            </span>

            {!isAccountScope && signal.author_role_fit && signal.author_role_fit !== "Unknown" && (
              <span
                className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-medium ${getRoleFitStyle(
                  signal.author_role_fit
                )}`}
              >
                <UserCheck className="h-3 w-3" />
                {signal.author_role_fit}
              </span>
            )}
            <span className="rounded bg-slate-950 px-2 py-0.5 text-[11px] text-slate-400">
              {formatRelativeAge(signal.published_at)}
            </span>
            <span className="rounded border border-slate-700/80 bg-slate-800/70 px-2 py-0.5 text-[11px] font-medium text-slate-200">
              {signal.signal_type}
            </span>
            {signal.contact_location && (
              <span className="inline-flex items-center gap-1 rounded bg-slate-950 px-2 py-0.5 text-[11px] text-slate-400">
                <MapPin className="h-3 w-3 text-slate-500" />
                {signal.contact_location}
              </span>
            )}
            {signal.status !== "new" && (
              <span
                className={`rounded border px-2 py-0.5 text-[11px] font-medium capitalize ${
                  signal.status === "actioned"
                    ? "border-cyan-500/30 bg-cyan-500/15 text-cyan-300"
                    : signal.status === "reviewed"
                    ? "border-emerald-500/30 bg-emerald-500/15 text-emerald-300"
                    : signal.status === "queued"
                    ? "border-indigo-500/30 bg-indigo-500/15 text-indigo-300"
                    : "border-rose-500/30 bg-rose-950/50 text-rose-300"
                }`}
              >
                {signal.status}
              </span>
            )}
            {signal.dismiss_reason && (
              <span className="rounded border border-rose-500/30 bg-rose-950/50 px-2 py-0.5 text-[11px] font-medium text-rose-300">
                Reason: {signal.dismiss_reason}
              </span>
            )}
          </div>
        </div>

        {/* Confidence Badge */}
        <div className="flex items-center gap-2">
          <span
            className={`rounded-full border px-2.5 py-0.5 font-mono text-xs font-bold ${getConfidenceStyle(
              signal.confidence
            )}`}
          >
            {Math.round(signal.confidence * 100)}%
          </span>
        </div>
      </div>

      {/* Highlighted Evidence Quote */}
      <div className="mt-3 rounded-lg border-l-4 border-emerald-500 bg-slate-950/90 p-3">
        <div className="mb-1 flex items-center justify-between text-[11px] text-slate-400">
          <span className="font-semibold uppercase tracking-wider text-emerald-400">
            Evidence Quote
          </span>
          {signal.quote_verified && (
            <span className="inline-flex items-center gap-1 text-emerald-400/90">
              <ShieldCheck className="h-3.5 w-3.5" />
              Verbatim Verified
            </span>
          )}
        </div>
        <blockquote className="text-sm leading-relaxed text-slate-100">
          “{signal.evidence_quote}”
        </blockquote>

        {signal.activity_text.length > signal.evidence_quote.length + 15 && (
          <div className="mt-2">
            <button
              type="button"
              onClick={() => setShowFullText((prev) => !prev)}
              className="text-xs font-medium text-cyan-400 hover:text-cyan-300"
            >
              {showFullText ? "Hide full text" : "Show full text"}
            </button>
            {showFullText && (
              <p className="mt-2 rounded border border-slate-800 bg-slate-900/70 p-2.5 text-xs leading-relaxed text-slate-300">
                {signal.activity_text}
              </p>
            )}
          </div>
        )}
      </div>

      {/* Reasoning + Persona Rationale */}
      {(signal.reasoning || signal.persona_rationale) && (
        <div className="mt-2 space-y-1 text-xs text-slate-400">
          {signal.reasoning && (
            <p>
              <span className="font-semibold text-slate-300">Why it matched:</span>{" "}
              {signal.reasoning}
            </p>
          )}
          {signal.persona_rationale && (
            <p>
              <span className="font-semibold text-cyan-300/90">
                {isAccountScope ? "Account angle:" : "Persona fit:"}
              </span>{" "}
              {signal.persona_rationale}
            </p>
          )}
        </div>
      )}

      {/* Agent Notes Banner */}
      {signal.agent_notes && (
        <div className="mt-2 rounded-lg border border-indigo-500/30 bg-indigo-950/30 px-3 py-2 text-xs text-indigo-200">
          <span className="font-semibold text-indigo-300">Agent Note: </span>
          {signal.agent_notes}
        </div>
      )}

      {/* Expandable Parent Post Context */}
      {signal.parent_post_text && (
        <div className="mt-2.5">
          <button
            type="button"
            onClick={() => setShowParentPost((prev) => !prev)}
            className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-400 hover:text-slate-200 transition-colors"
          >
            {showParentPost ? (
              <ChevronUp className="h-3.5 w-3.5" />
            ) : (
              <ChevronDown className="h-3.5 w-3.5" />
            )}
            <span>Parent Post Context</span>
          </button>
          {showParentPost && (
            <div className="mt-2 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs leading-relaxed text-slate-300">
              {signal.parent_post_text}
            </div>
          )}
        </div>
      )}

      {/* Suggested Outreach Angle + 1-Click Copy */}
      <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950/75 p-3">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1 rounded-md border border-slate-800 bg-slate-900 p-0.5">
            <button
              type="button"
              onClick={() => setActiveCopyTab("email")}
              className={`rounded px-2.5 py-1 text-[11px] font-medium transition-colors ${
                activeCopyTab === "email"
                  ? "bg-slate-800 text-emerald-300"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Suggested Outreach Angle
            </button>
            {signal.linkedin_note && (
              <button
                type="button"
                onClick={() => setActiveCopyTab("linkedin")}
                className={`rounded px-2.5 py-1 text-[11px] font-medium transition-colors ${
                  activeCopyTab === "linkedin"
                    ? "bg-slate-800 text-cyan-300"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                LinkedIn Note ({signal.linkedin_note.length}/280)
              </button>
            )}
          </div>

          <button
            type="button"
            onClick={() => void copyText(activeOutreachText, activeCopyTab)}
            className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-xs font-semibold text-emerald-300 hover:bg-emerald-500/25 transition-colors"
          >
            {copiedKey === activeCopyTab ? (
              <>
                <Check className="h-3.5 w-3.5" />
                Copied!
              </>
            ) : (
              <>
                <Copy className="h-3.5 w-3.5" />
                Copy Angle
              </>
            )}
          </button>
        </div>
        <p className="text-xs leading-relaxed text-slate-200">{activeOutreachText}</p>
      </div>

      {/* Footer Actions + Quick Dismiss Reason Dropdown */}
      <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-slate-800/80 pt-3">
        <a
          href={signal.post_url}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-cyan-400 hover:text-cyan-300 transition-colors"
        >
          <span>Open Source</span>
          <ExternalLink className="h-3.5 w-3.5" />
        </a>

        <div className="relative flex items-center gap-2">
          {signal.status !== "queued" && (
            <button
              type="button"
              disabled={updating}
              onClick={() => void handleStatusClick("queued")}
              className="inline-flex items-center gap-1 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1.5 text-xs font-medium text-indigo-300 hover:bg-indigo-500/25 disabled:opacity-40 transition-colors"
            >
              <BookmarkPlus className="h-3.5 w-3.5" />
              Queue
            </button>
          )}

          {signal.status !== "reviewed" && (
            <button
              type="button"
              disabled={updating}
              onClick={() => void handleStatusClick("reviewed")}
              className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1.5 text-xs font-medium text-emerald-300 hover:bg-emerald-500/25 disabled:opacity-40 transition-colors"
            >
              <CheckCheck className="h-3.5 w-3.5" />
              Reviewed
            </button>
          )}

          {signal.status !== "actioned" && (
            <button
              type="button"
              disabled={updating}
              onClick={() => void handleStatusClick("actioned")}
              className="inline-flex items-center gap-1 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1.5 text-xs font-medium text-cyan-300 hover:bg-cyan-500/25 disabled:opacity-40 transition-colors"
            >
              <Send className="h-3.5 w-3.5" />
              Actioned
            </button>
          )}

          {signal.status !== "dismissed" ? (
            <div className="relative">
              <button
                type="button"
                disabled={updating}
                onClick={() => setShowDismissMenu((prev) => !prev)}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800/80 px-2.5 py-1.5 text-xs font-medium text-slate-300 hover:border-rose-500/40 hover:bg-rose-500/15 hover:text-rose-300 disabled:opacity-40 transition-colors"
              >
                <X className="h-3.5 w-3.5" />
                Dismiss
                <ChevronDown className="h-3 w-3 opacity-70" />
              </button>

              {showDismissMenu && (
                <div className="absolute right-0 bottom-full z-30 mb-1.5 w-48 rounded-lg border border-slate-700 bg-slate-950 p-1 shadow-xl">
                  <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                    Dismiss Reason
                  </div>
                  {DISMISS_REASONS.map((reason) => (
                    <button
                      key={reason}
                      type="button"
                      onClick={() => void handleStatusClick("dismissed", reason)}
                      className="flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-left text-xs text-slate-200 hover:bg-rose-500/15 hover:text-rose-200 transition-colors"
                    >
                      <span>{reason}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <button
              type="button"
              disabled={updating}
              onClick={() => void handleStatusClick("new", null)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-300 hover:text-white disabled:opacity-40"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              Restore
            </button>
          )}
        </div>
      </div>
    </article>
  );
}
