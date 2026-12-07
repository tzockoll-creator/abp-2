import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  Building2,
  FileSpreadsheet,
  Plus,
  Radar,
  Search,
  Trash2,
  CheckSquare,
  Square,
  Globe,
  Clock,
} from "lucide-react";
import { createAccount, deleteAccount, fetchAccounts } from "../api";
import type { AccountItem, CoverageStatus } from "../types";
import { AccountImportModal } from "./AccountImportModal";

interface BookOfBusinessViewProps {
  onResearchAccounts: (accounts: AccountItem[]) => void;
  onAccountsChanged?: (total: number) => void;
}

const SOURCE_LABELS: { key: string; short: string }[] = [
  { key: "linkedin", short: "LI" },
  { key: "jobs", short: "Jobs" },
  { key: "news_blogs", short: "News" },
  { key: "sec_edgar", short: "SEC" },
  { key: "talks", short: "Talks" },
  { key: "github", short: "GH" },
];

function coverageBadgeStyle(status: CoverageStatus): string {
  switch (status) {
    case "succeeded":
      return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
    case "empty":
      return "border-slate-700 bg-slate-900 text-slate-300";
    case "running":
      return "border-cyan-500/40 bg-cyan-500/15 text-cyan-300";
    case "failed":
      return "border-rose-500/40 bg-rose-950/60 text-rose-300";
    case "skipped":
    case "unavailable":
      return "border-amber-500/30 bg-amber-500/10 text-amber-300";
    default:
      return "border-slate-800 bg-slate-950 text-slate-500";
  }
}

function formatFreshness(iso?: string | null): string {
  if (!iso) return "Never researched";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "Researched";
  const diffHours = Math.max(0, Math.floor((Date.now() - dt.getTime()) / (1000 * 60 * 60)));
  if (diffHours < 1) return "Just now";
  if (diffHours < 24) return `${diffHours}h ago`;
  const days = Math.floor(diffHours / 24);
  return `${days}d ago`;
}

export function BookOfBusinessView({
  onResearchAccounts,
  onAccountsChanged,
}: BookOfBusinessViewProps) {
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [total, setTotal] = useState(0);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [showImportModal, setShowImportModal] = useState(false);
  const [showAddForm, setShowAddForm] = useState(false);

  // Add account inline form state
  const [newName, setNewName] = useState("");
  const [newCrmId, setNewCrmId] = useState("");
  const [newDomain, setNewDomain] = useState("");
  const [newIndustry, setNewIndustry] = useState("");
  const [newTerritory, setNewTerritory] = useState("");
  const [newOwner, setNewOwner] = useState("");
  const [newTechs, setNewTechs] = useState("");
  const [newNotes, setNewNotes] = useState("");
  const [submittingAdd, setSubmittingAdd] = useState(false);

  const loadAccounts = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchAccounts({ search: search.trim() || undefined, limit: 200 });
      setAccounts(res.items);
      setTotal(res.total);
      onAccountsChanged?.(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load accounts");
    } finally {
      setLoading(false);
    }
  }, [search, onAccountsChanged]);

  useEffect(() => {
    void loadAccounts();
  }, [loadAccounts]);

  const toggleSelect = (id: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleSelectAll = () => {
    if (selectedIds.size === accounts.length && accounts.length > 0) {
      setSelectedIds(new Set());
    } else {
      setSelectedIds(new Set(accounts.slice(0, 50).map((a) => a.id)));
    }
  };

  const handleAddSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!newName.trim()) return;
    setSubmittingAdd(true);
    setError(null);
    try {
      await createAccount({
        canonical_name: newName.trim(),
        crm_id: newCrmId.trim() || undefined,
        domain: newDomain.trim() || undefined,
        industry: newIndustry.trim() || undefined,
        territory: newTerritory.trim() || undefined,
        owner: newOwner.trim() || undefined,
        notes: newNotes.trim() || undefined,
        known_technologies: newTechs
          .split(/[,;]/)
          .map((s) => s.trim())
          .filter(Boolean),
      });
      setNewName("");
      setNewCrmId("");
      setNewDomain("");
      setNewIndustry("");
      setNewTerritory("");
      setNewOwner("");
      setNewTechs("");
      setNewNotes("");
      setShowAddForm(false);
      await loadAccounts();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to add account");
    } finally {
      setSubmittingAdd(false);
    }
  };

  const handleDelete = async (id: number) => {
    try {
      await deleteAccount(id);
      setSelectedIds((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
      await loadAccounts();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete account");
    }
  };

  const selectedAccounts = accounts.filter((a) => selectedIds.has(a.id));

  return (
    <div className="space-y-4">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/80 p-4 shadow-lg">
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-2">
            <Building2 className="h-4 w-4 text-emerald-400" />
            <h2 className="text-sm font-semibold text-white">
              Persistent Book of Business
            </h2>
            <span className="rounded-full bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-emerald-300">
              {total} account{total === 1 ? "" : "s"}
            </span>
          </div>

          <div className="relative">
            <Search className="pointer-events-none absolute top-2 left-2.5 h-3.5 w-3.5 text-slate-500" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search name, domain, CRM ID..."
              className="w-60 rounded-lg border border-slate-700 bg-slate-950 py-1.5 pr-3 pl-8 text-xs text-slate-200 placeholder-slate-500 focus:border-emerald-500 focus:outline-none"
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {selectedAccounts.length > 0 && (
            <button
              type="button"
              onClick={() => onResearchAccounts(selectedAccounts)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-emerald-400 transition-colors"
            >
              <Radar className="h-3.5 w-3.5" />
              Research Selected ({selectedAccounts.length})
            </button>
          )}
          <button
            type="button"
            onClick={() => setShowAddForm((prev) => !prev)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <Plus className="h-3.5 w-3.5 text-emerald-400" />
            Add Account
          </button>
          <button
            type="button"
            onClick={() => setShowImportModal(true)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25"
          >
            <FileSpreadsheet className="h-3.5 w-3.5" />
            Import CSV
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-4 py-2.5 text-xs text-rose-200">
          {error}
        </div>
      )}

      {/* Inline Add Account Form */}
      {showAddForm && (
        <form
          onSubmit={(e) => void handleAddSubmit(e)}
          className="grid grid-cols-1 gap-3 rounded-xl border border-slate-800 bg-slate-900/90 p-4 sm:grid-cols-3"
        >
          <input
            required
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            placeholder="Company / Canonical Name *"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <input
            value={newDomain}
            onChange={(e) => setNewDomain(e.target.value)}
            placeholder="Domain (e.g. academy.com)"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <input
            value={newCrmId}
            onChange={(e) => setNewCrmId(e.target.value)}
            placeholder="CRM ID (optional)"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <input
            value={newIndustry}
            onChange={(e) => setNewIndustry(e.target.value)}
            placeholder="Industry"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <input
            value={newTerritory}
            onChange={(e) => setNewTerritory(e.target.value)}
            placeholder="Territory"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <input
            value={newOwner}
            onChange={(e) => setNewOwner(e.target.value)}
            placeholder="Account Owner"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <input
            value={newTechs}
            onChange={(e) => setNewTechs(e.target.value)}
            placeholder="Known Techs (comma-separated, e.g. SAP, Snowflake)"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 sm:col-span-2 focus:border-emerald-500 focus:outline-none"
          />
          <input
            value={newNotes}
            onChange={(e) => setNewNotes(e.target.value)}
            placeholder="Notes / Opportunity Context"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
          />
          <div className="flex justify-end gap-2 sm:col-span-3">
            <button
              type="button"
              onClick={() => setShowAddForm(false)}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submittingAdd || !newName.trim()}
              className="rounded-lg bg-emerald-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-40"
            >
              {submittingAdd ? "Saving..." : "Save Account"}
            </button>
          </div>
        </form>
      )}

      {/* Accounts Table */}
      {accounts.length === 0 && !loading ? (
        <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-900/40 px-6 py-16 text-center">
          <Building2 className="mb-3 h-9 w-9 text-slate-600" />
          <h3 className="text-sm font-semibold text-slate-300">No saved accounts yet</h3>
          <p className="mt-1 max-w-md text-xs text-slate-500">
            Import a CSV book of business or add accounts manually. Every imported account is preserved
            even before any signals are discovered, with per-source research coverage and freshness.
          </p>
        </div>
      ) : (
        <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/70 shadow-lg">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-slate-950/90 text-[11px] uppercase tracking-wider text-slate-400">
              <tr>
                <th className="w-9 px-3 py-3">
                  <button
                    type="button"
                    onClick={toggleSelectAll}
                    title="Select up to 50 accounts"
                    className="text-slate-400 hover:text-white"
                  >
                    {selectedIds.size > 0 && selectedIds.size === accounts.length ? (
                      <CheckSquare className="h-4 w-4 text-emerald-400" />
                    ) : (
                      <Square className="h-4 w-4" />
                    )}
                  </button>
                </th>
                <th className="px-3 py-3">Account</th>
                <th className="px-3 py-3">Owner / Territory</th>
                <th className="px-3 py-3">Source Coverage</th>
                <th className="px-3 py-3">Freshness & Signals</th>
                <th className="px-3 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {accounts.map((acct) => {
                const checked = selectedIds.has(acct.id);
                return (
                  <tr
                    key={acct.id}
                    className={`transition-colors hover:bg-slate-800/40 ${
                      checked ? "bg-emerald-950/20" : ""
                    }`}
                  >
                    <td className="px-3 py-3 align-top">
                      <button
                        type="button"
                        onClick={() => toggleSelect(acct.id)}
                        className="text-slate-400 hover:text-white"
                      >
                        {checked ? (
                          <CheckSquare className="h-4 w-4 text-emerald-400" />
                        ) : (
                          <Square className="h-4 w-4" />
                        )}
                      </button>
                    </td>
                    <td className="px-3 py-3 align-top">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-semibold text-slate-100">{acct.canonical_name}</span>
                        {acct.crm_id && (
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                            {acct.crm_id}
                          </span>
                        )}
                        {acct.parent_account_name && (
                          <span className="rounded border border-indigo-500/30 bg-indigo-500/10 px-1.5 py-0.5 text-[10px] text-indigo-300">
                            Sub of {acct.parent_account_name}
                          </span>
                        )}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
                        {acct.domain && (
                          <span className="inline-flex items-center gap-1 text-cyan-300/90">
                            <Globe className="h-3 w-3" />
                            {acct.domain}
                          </span>
                        )}
                        {acct.industry && <span>{acct.industry}</span>}
                        {acct.geography && <span>· {acct.geography}</span>}
                      </div>
                      {acct.known_technologies.length > 0 && (
                        <div className="mt-1.5 flex flex-wrap gap-1">
                          {acct.known_technologies.slice(0, 5).map((t, idx) => (
                            <span
                              key={idx}
                              className="rounded border border-slate-700/80 bg-slate-950 px-1.5 py-0.5 text-[10px] text-slate-300"
                            >
                              {t.name}
                            </span>
                          ))}
                        </div>
                      )}
                    </td>
                    <td className="px-3 py-3 align-top text-[11px] text-slate-300">
                      <div>{acct.owner || <span className="text-slate-600">Unassigned</span>}</div>
                      {acct.territory && (
                        <div className="text-slate-400">{acct.territory}</div>
                      )}
                    </td>
                    <td className="px-3 py-3 align-top">
                      <div className="flex flex-wrap gap-1">
                        {SOURCE_LABELS.map((s) => {
                          const cov = acct.coverage?.[s.key];
                          const status = cov?.status || "pending";
                          return (
                            <span
                              key={s.key}
                              title={`${s.key}: ${status}${cov?.items_found ? ` (${cov.items_found} items)` : ""}${
                                cov?.last_error ? ` — ${cov.last_error}` : ""
                              }`}
                              className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${coverageBadgeStyle(
                                status
                              )}`}
                            >
                              {s.short}:{status === "succeeded" ? cov?.items_found ?? "✓" : status.slice(0, 4)}
                            </span>
                          );
                        })}
                      </div>
                    </td>
                    <td className="px-3 py-3 align-top text-[11px]">
                      <div className="flex items-center gap-1 text-slate-300">
                        <Clock className="h-3 w-3 text-slate-500" />
                        <span>{formatFreshness(acct.last_researched_at)}</span>
                      </div>
                      <div className="mt-0.5 text-slate-400">
                        <span className="font-mono font-semibold text-emerald-300">
                          {acct.signal_count}
                        </span>{" "}
                        signals ·{" "}
                        <span className="font-mono text-slate-300">{acct.evidence_count}</span>{" "}
                        evidence
                      </div>
                    </td>
                    <td className="px-3 py-3 align-top text-right">
                      <div className="inline-flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => onResearchAccounts([acct])}
                          className="rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2 py-1 text-[11px] font-medium text-emerald-300 hover:bg-emerald-500/25"
                        >
                          Research
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleDelete(acct.id)}
                          title="Delete account"
                          className="rounded-md border border-slate-800 p-1 text-slate-500 hover:border-rose-500/40 hover:text-rose-300"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {showImportModal && (
        <AccountImportModal
          onClose={() => setShowImportModal(false)}
          onImported={loadAccounts}
        />
      )}
    </div>
  );
}
