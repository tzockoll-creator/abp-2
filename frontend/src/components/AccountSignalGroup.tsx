import { useState } from "react";
import {
  Building2,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  MapPin,
  Sparkles,
  UserCheck,
  Users,
} from "lucide-react";
import type { DismissReason, SignalItem, SignalStatus } from "../types";
import { SignalCard, getSourceBadgeMeta } from "./SignalCard";

interface AccountSignalGroupProps {
  accountName: string;
  signals: SignalItem[];
  onStatusUpdate: (
    signalId: number,
    status: SignalStatus,
    dismissReason?: DismissReason | null
  ) => Promise<void>;
}

interface PersonRollup {
  key: string;
  name: string;
  title: string;
  linkedinUrl: string;
  location?: string | null;
  roleFit: SignalItem["author_role_fit"];
  topConfidence: number;
  signals: SignalItem[];
  sourceCounts: Record<string, number>;
}

function buildPersonRollups(personSignals: SignalItem[]): PersonRollup[] {
  const byKey = new Map<string, PersonRollup>();
  for (const sig of personSignals) {
    const key =
      (sig.contact_linkedin_url || "").trim().toLowerCase() ||
      `name:${(sig.contact_name || "unknown").trim().toLowerCase()}`;
    let entry = byKey.get(key);
    if (!entry) {
      entry = {
        key,
        name: sig.contact_name || "Contact",
        title: sig.contact_title || "",
        linkedinUrl: sig.contact_linkedin_url || "",
        location: sig.contact_location,
        roleFit: sig.author_role_fit,
        topConfidence: sig.confidence,
        signals: [],
        sourceCounts: {},
      };
      byKey.set(key, entry);
    }
    entry.signals.push(sig);
    if (sig.confidence > entry.topConfidence) {
      entry.topConfidence = sig.confidence;
      if (sig.contact_title) entry.title = sig.contact_title;
      if (sig.author_role_fit && sig.author_role_fit !== "Unknown") {
        entry.roleFit = sig.author_role_fit;
      }
    }
    if (!entry.location && sig.contact_location) {
      entry.location = sig.contact_location;
    }
    const badge = getSourceBadgeMeta(sig).label;
    entry.sourceCounts[badge] = (entry.sourceCounts[badge] ?? 0) + 1;
  }

  return Array.from(byKey.values()).sort((a, b) => b.topConfidence - a.topConfidence);
}

export function AccountSignalGroup({
  accountName,
  signals,
  onStatusUpdate,
}: AccountSignalGroupProps) {
  const [showAccountTriggers, setShowAccountTriggers] = useState(true);
  const [expandedContacts, setExpandedContacts] = useState<Record<string, boolean>>({});

  const accountSignals = signals.filter((s) => s.scope === "account");
  const personSignals = signals.filter((s) => s.scope !== "account");
  const personRollups = buildPersonRollups(personSignals);
  const maxConf = Math.max(...signals.map((s) => s.confidence), 0);

  const isContactExpanded = (key: string, idx: number) =>
    expandedContacts[key] ?? idx < 2;

  const toggleContact = (key: string, idx: number) => {
    setExpandedContacts((prev) => ({
      ...prev,
      [key]: !(prev[key] ?? idx < 2),
    }));
  };

  return (
    <section className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60 shadow-lg">
      {/* Account Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-slate-900/95 px-4 py-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-indigo-500/30 bg-indigo-500/15">
            <Building2 className="h-4 w-4 text-indigo-300" />
          </div>
          <div>
            <h3 className="text-sm font-bold text-white">{accountName}</h3>
            <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
              <span>{accountSignals.length} account trigger(s)</span>
              <span>·</span>
              <span>
                {personRollups.length} person contact(s) ({personSignals.length} signal
                {personSignals.length === 1 ? "" : "s"})
              </span>
            </div>
          </div>
        </div>

        <span className="rounded-full border border-emerald-500/30 bg-emerald-500/15 px-2.5 py-0.5 font-mono text-xs font-semibold text-emerald-300">
          Top {Math.round(maxConf * 100)}%
        </span>
      </div>

      <div className="space-y-4 p-4">
        {/* Account Context Band (Jobs, SEC/Earnings, News & Blogs, GitHub) */}
        {accountSignals.length > 0 && (
          <div className="rounded-xl border border-indigo-500/25 bg-indigo-950/20 p-3">
            <button
              type="button"
              onClick={() => setShowAccountTriggers((prev) => !prev)}
              className="flex w-full items-center justify-between text-left"
            >
              <div className="flex items-center gap-2">
                <Sparkles className="h-3.5 w-3.5 text-amber-400" />
                <span className="text-xs font-semibold uppercase tracking-wider text-indigo-200">
                  Account Context ({accountSignals.length})
                </span>
                <div className="hidden flex-wrap gap-1 sm:flex">
                  {Array.from(new Set(accountSignals.map((s) => getSourceBadgeMeta(s).label))).map(
                    (lbl) => (
                      <span
                        key={lbl}
                        className="rounded border border-slate-700 bg-slate-900/80 px-1.5 py-0.5 text-[10px] text-slate-300"
                      >
                        {lbl}
                      </span>
                    )
                  )}
                </div>
              </div>
              {showAccountTriggers ? (
                <ChevronUp className="h-4 w-4 text-slate-400" />
              ) : (
                <ChevronDown className="h-4 w-4 text-slate-400" />
              )}
            </button>

            {showAccountTriggers && (
              <div className="mt-3 space-y-2.5">
                {accountSignals.map((sig) => (
                  <SignalCard
                    key={sig.id}
                    signal={sig}
                    onStatusUpdate={onStatusUpdate}
                    compact
                  />
                ))}
              </div>
            )}
          </div>
        )}

        {/* Person Signals Rolled Up by Contact */}
        {personRollups.length > 0 && (
          <div className="space-y-2.5">
            <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              <Users className="h-3.5 w-3.5 text-cyan-400" />
              <span>Person Signals ({personRollups.length} contacts)</span>
            </div>

            {personRollups.map((person, idx) => {
              const open = isContactExpanded(person.key, idx);
              return (
                <div
                  key={person.key}
                  className="rounded-xl border border-slate-800/90 bg-slate-950/50"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5">
                    <button
                      type="button"
                      onClick={() => toggleContact(person.key, idx)}
                      className="flex min-w-0 flex-1 items-center gap-2 text-left"
                    >
                      {open ? (
                        <ChevronUp className="h-4 w-4 shrink-0 text-slate-400" />
                      ) : (
                        <ChevronDown className="h-4 w-4 shrink-0 text-slate-400" />
                      )}
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-semibold text-slate-100">
                            {person.name}
                          </span>
                          {person.title && (
                            <span className="truncate text-xs text-slate-400">
                              · {person.title}
                            </span>
                          )}
                          {person.roleFit && person.roleFit !== "Unknown" && (
                            <span className="inline-flex items-center gap-1 rounded border border-emerald-500/30 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">
                              <UserCheck className="h-2.5 w-2.5" />
                              {person.roleFit}
                            </span>
                          )}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-1.5">
                          {Object.entries(person.sourceCounts).map(([label, count]) => (
                            <span
                              key={label}
                              className="rounded border border-slate-700/80 bg-slate-900 px-1.5 py-0.5 text-[10px] text-cyan-300"
                            >
                              {label}
                              {count > 1 ? ` ×${count}` : ""}
                            </span>
                          ))}
                          {person.location && (
                            <span className="inline-flex items-center gap-0.5 text-[10px] text-slate-500">
                              <MapPin className="h-2.5 w-2.5" />
                              {person.location}
                            </span>
                          )}
                        </div>
                      </div>
                    </button>

                    <div className="flex items-center gap-2">
                      <span className="rounded-full border border-cyan-500/30 bg-cyan-500/15 px-2 py-0.5 font-mono text-[11px] font-bold text-cyan-300">
                        {Math.round(person.topConfidence * 100)}%
                      </span>
                      {person.linkedinUrl && (
                        <a
                          href={person.linkedinUrl}
                          target="_blank"
                          rel="noreferrer"
                          className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-cyan-300"
                          title="Open LinkedIn Profile"
                        >
                          <ExternalLink className="h-3.5 w-3.5" />
                        </a>
                      )}
                    </div>
                  </div>

                  {open && (
                    <div className="space-y-2.5 border-t border-slate-800/80 p-3">
                      {person.signals.map((sig) => (
                        <SignalCard
                          key={sig.id}
                          signal={sig}
                          onStatusUpdate={onStatusUpdate}
                          compact
                        />
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
