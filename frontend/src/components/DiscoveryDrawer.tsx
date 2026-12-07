import { useState } from "react";
import { ChevronDown, ChevronUp, Users, ExternalLink, Search, Building2, MapPin } from "lucide-react";
import type { ScanDetail } from "../types";

interface DiscoveryDrawerProps {
  scan: ScanDetail | null;
}

function getRoleFitBadgeClass(fit?: string | null): string {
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

export function DiscoveryDrawer({ scan }: DiscoveryDrawerProps) {
  const [isOpen, setIsOpen] = useState(true);

  if (!scan) return null;

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/80 shadow-lg">
      <button
        type="button"
        onClick={() => setIsOpen((prev) => !prev)}
        className="flex w-full items-center justify-between px-4 py-3 text-left hover:bg-slate-800/40 transition-colors rounded-xl"
      >
        <div className="flex items-center gap-2">
          <Users className="h-4 w-4 text-indigo-400" />
          <span className="text-xs font-semibold tracking-wider text-slate-200 uppercase">
            Pain Queries & Backed-In Authors ({scan.contacts.length})
          </span>
        </div>
        {isOpen ? (
          <ChevronUp className="h-4 w-4 text-slate-400" />
        ) : (
          <ChevronDown className="h-4 w-4 text-slate-400" />
        )}
      </button>

      {isOpen && (
        <div className="space-y-3 border-t border-slate-800/80 px-4 py-3">
          {scan.search_queries && scan.search_queries.length > 0 && (
            <div>
              <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium text-slate-400">
                <Search className="h-3.5 w-3.5 text-emerald-400" />
                Generated LinkedIn Pain Queries
              </div>
              <div className="flex flex-wrap gap-1.5">
                {scan.search_queries.map((q) => (
                  <span
                    key={q}
                    className="rounded-md border border-slate-700/80 bg-slate-950 px-2 py-0.5 font-mono text-[10px] text-emerald-300/90"
                  >
                    {q}
                  </span>
                ))}
              </div>
            </div>
          )}

          {scan.target_accounts && scan.target_accounts.length > 0 && (
            <div>
              <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium text-slate-400">
                <Building2 className="h-3.5 w-3.5 text-indigo-400" />
                Scoped Book of Business ({scan.target_accounts.length})
              </div>
              <div className="flex flex-wrap gap-1.5">
                {scan.target_accounts.map((acct) => (
                  <span
                    key={acct}
                    className="rounded-md border border-indigo-500/30 bg-indigo-500/10 px-2 py-0.5 text-[11px] text-indigo-200"
                  >
                    {acct}
                  </span>
                ))}
              </div>
            </div>
          )}

          {scan.pain_indicators.length > 0 && (
            <div>
              <div className="mb-1 text-[11px] font-medium text-slate-400">
                Pain-Point Watchlist
              </div>
              <ul className="space-y-1 text-[11px] text-slate-300">
                {scan.pain_indicators.map((pain) => (
                  <li key={pain} className="flex items-start gap-1.5">
                    <span className="mt-1 inline-block h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400/80" />
                    <span>{pain}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          <div>
            <div className="mb-1.5 text-[11px] font-medium text-slate-400">
              Backed-In LinkedIn Authors
            </div>
            {scan.contacts.length === 0 ? (
              <p className="text-xs text-slate-500">
                Authors are discovered organically once matching posts/comments are scored.
              </p>
            ) : (
              <ul className="space-y-1.5">
                {scan.contacts.map((contact) => (
                  <li
                    key={contact.id}
                    className="flex items-start justify-between gap-2 rounded-lg border border-slate-800/80 bg-slate-950/70 px-2.5 py-2"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="truncate text-xs font-semibold text-slate-100">
                          {contact.name}
                        </span>
                        {contact.persona_fit && contact.persona_fit !== "Unknown" && (
                          <span
                            className={`rounded border px-1.5 py-0.5 text-[9px] font-semibold uppercase ${getRoleFitBadgeClass(
                              contact.persona_fit
                            )}`}
                          >
                            {contact.persona_fit}
                          </span>
                        )}
                      </div>
                      <div className="truncate text-[11px] text-slate-400">
                        {contact.title}
                        {contact.company ? ` · ${contact.company}` : ""}
                      </div>
                      {contact.location && (
                        <div className="mt-0.5 flex items-center gap-1 truncate text-[10px] text-slate-500">
                          <MapPin className="h-2.5 w-2.5 shrink-0 text-slate-500" />
                          <span>{contact.location}</span>
                        </div>
                      )}
                    </div>
                    <a
                      href={contact.linkedin_url}
                      target="_blank"
                      rel="noreferrer"
                      className="shrink-0 rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-cyan-300 transition-colors"
                      title="Open LinkedIn Profile"
                    >
                      <ExternalLink className="h-3.5 w-3.5" />
                    </a>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
