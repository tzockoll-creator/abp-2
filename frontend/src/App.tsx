import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Radar, RefreshCw, Inbox, ChevronLeft, ChevronRight, Building2, Award } from "lucide-react";
import {
  cancelScan,
  createScan,
  fetchAccounts,
  fetchHealth,
  fetchScan,
  fetchScans,
  fetchSignalsPage,
  getSignalsCsvUrl,
  patchSignal,
  retryScan,
} from "./api";
import type {
  AccountItem,
  DismissReason,
  HealthStatus,
  ScanCreatePayload,
  ScanDetail,
  ScanSummary,
  SignalItem,
  SignalSource,
  SignalStatus,
} from "./types";
import { NewScanForm } from "./components/NewScanForm";
import { PipelineTracker } from "./components/PipelineTracker";
import { DiscoveryDrawer } from "./components/DiscoveryDrawer";
import { FilterBar } from "./components/FilterBar";
import { SignalCard } from "./components/SignalCard";
import { AccountSignalGroup } from "./components/AccountSignalGroup";
import { BookOfBusinessView } from "./components/BookOfBusinessView";
import { PrioritiesView } from "./components/PrioritiesView";

const PAGE_SIZE = 50;

const EMPTY_STATUS_COUNTS: Record<string, number> = {
  all: 0,
  new: 0,
  queued: 0,
  reviewed: 0,
  actioned: 0,
  dismissed: 0,
};

export default function App() {
  const [activeTab, setActiveTab] = useState<"signals" | "book" | "priorities">("signals");
  const [accountCount, setAccountCount] = useState<number>(0);
  const [preselectedAccounts, setPreselectedAccounts] = useState<AccountItem[]>([]);

  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [scans, setScans] = useState<ScanSummary[]>([]);
  const [activeScan, setActiveScan] = useState<ScanDetail | null>(null);

  // Signal Feed filters (server-side)
  const [filterScanId, setFilterScanId] = useState<number | null>(null);
  const [selectedSource, setSelectedSource] = useState<SignalSource | "all">("all");
  const [viewMode, setViewMode] = useState<"account" | "flat">("account");
  const [minConfidence, setMinConfidence] = useState<number>(0.75);
  const [selectedStatus, setSelectedStatus] = useState<SignalStatus | "all">("new");
  const [offset, setOffset] = useState<number>(0);

  // Paginated server results + accurate SQL counts
  const [signals, setSignals] = useState<SignalItem[]>([]);
  const [totalSignals, setTotalSignals] = useState<number>(0);
  const [hasMore, setHasMore] = useState<boolean>(false);
  const [statusCounts, setStatusCounts] = useState<Record<string, number>>(EMPTY_STATUS_COUNTS);
  const [sourceCounts, setSourceCounts] = useState<Record<string, number>>({});

  const [isLoadingSignals, setIsLoadingSignals] = useState(false);
  const [isSubmittingScan, setIsSubmittingScan] = useState(false);
  const [isRetryingScan, setIsRetryingScan] = useState(false);
  const [bannerError, setBannerError] = useState<string | null>(null);

  // Race-condition protection: AbortController + monotonic request sequence
  const signalsAbortRef = useRef<AbortController | null>(null);
  const signalsRequestSeqRef = useRef<number>(0);

  const loadSignals = useCallback(async () => {
    signalsAbortRef.current?.abort();
    const controller = new AbortController();
    signalsAbortRef.current = controller;
    const reqSeq = ++signalsRequestSeqRef.current;

    setIsLoadingSignals(true);
    try {
      const page = await fetchSignalsPage({
        scanId: filterScanId,
        source: selectedSource,
        minConfidence,
        status: selectedStatus,
        limit: PAGE_SIZE,
        offset,
        signal: controller.signal,
      });
      if (reqSeq !== signalsRequestSeqRef.current) return;

      // If offset overshot total (e.g. after dismissing last item on page 2), snap back cleanly
      if (page.items.length === 0 && page.total > 0 && offset > 0) {
        const lastValidOffset = Math.max(0, Math.floor((page.total - 1) / PAGE_SIZE) * PAGE_SIZE);
        setOffset(lastValidOffset);
        return;
      }

      setSignals(page.items);
      setTotalSignals(page.total);
      setHasMore(page.has_more);
      setStatusCounts(page.status_counts);
      setSourceCounts(page.source_counts);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      if (reqSeq !== signalsRequestSeqRef.current) return;
      setBannerError(err instanceof Error ? err.message : "Failed to load signals");
    } finally {
      if (reqSeq === signalsRequestSeqRef.current) {
        setIsLoadingSignals(false);
      }
    }
  }, [filterScanId, selectedSource, minConfidence, selectedStatus, offset]);

  useEffect(() => {
    return () => {
      signalsAbortRef.current?.abort();
    };
  }, []);

  const loadInitialState = useCallback(async () => {
    try {
      const [healthData, scanList, acctPage] = await Promise.all([
        fetchHealth(),
        fetchScans(),
        fetchAccounts({ limit: 1 }),
      ]);
      setHealth(healthData);
      setScans(scanList);
      setAccountCount(acctPage.total);
      if (scanList.length > 0) {
        const latestDetail = await fetchScan(scanList[0].id);
        setActiveScan(latestDetail);
      }
    } catch (err) {
      setBannerError(
        err instanceof Error
          ? `Backend unreachable at localhost:8000 (${err.message})`
          : "Unable to connect to FastAPI backend"
      );
    }
  }, []);

  useEffect(() => {
    void loadInitialState();
  }, [loadInitialState]);

  useEffect(() => {
    void loadSignals();
  }, [loadSignals]);

  // Poll GET /api/scans/{id} every 2s while activeScan is queued or running
  useEffect(() => {
    if (!activeScan) return;
    if (activeScan.status !== "queued" && activeScan.status !== "running") return;

    const timer = window.setInterval(async () => {
      try {
        const updated = await fetchScan(activeScan.id);
        setActiveScan(updated);
        setScans((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
        if (
          updated.status === "completed" ||
          updated.status === "partial" ||
          updated.status === "interrupted" ||
          updated.status === "cancelled" ||
          updated.status === "failed"
        ) {
          const [freshHealth, freshScans] = await Promise.all([fetchHealth(), fetchScans()]);
          setHealth(freshHealth);
          setScans(freshScans);
          await loadSignals();
        }
      } catch {
        // transient poll error ignored
      }
    }, 2000);

    return () => window.clearInterval(timer);
  }, [activeScan, loadSignals]);

  const handleScanFilterChange = (scanId: number | null) => {
    setOffset(0);
    setFilterScanId(scanId);
  };

  const handleSourceChange = (source: SignalSource | "all") => {
    setOffset(0);
    setSelectedSource(source);
  };

  const handleMinConfidenceChange = (value: number) => {
    setOffset(0);
    setMinConfidence(value);
  };

  const handleStatusFilterChange = (status: SignalStatus | "all") => {
    setOffset(0);
    setSelectedStatus(status);
  };

  const handleStartScan = async (payload: ScanCreatePayload) => {
    setBannerError(null);
    setIsSubmittingScan(true);
    try {
      const created = await createScan(payload);
      setActiveScan(created);
      setOffset(0);
      setFilterScanId(created.id);
      setSelectedSource("all");
      setSelectedStatus("new");
      const updatedScans = await fetchScans();
      setScans(updatedScans);
      if (created.status === "completed" || created.status === "partial") {
        await loadSignals();
      }
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Failed to start scan");
    } finally {
      setIsSubmittingScan(false);
    }
  };

  const handleRetryScan = async (scanId: number, sources?: SignalSource[]) => {
    setBannerError(null);
    setIsRetryingScan(true);
    try {
      const updated = await retryScan(scanId, sources ? { sources } : undefined);
      setActiveScan(updated);
      setScans((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
      if (updated.status === "completed" || updated.status === "partial") {
        await loadSignals();
      }
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Failed to retry scan sources");
    } finally {
      setIsRetryingScan(false);
    }
  };

  const handleCancelScan = async (scanId: number) => {
    setBannerError(null);
    try {
      const updated = await cancelScan(scanId);
      setActiveScan(updated);
      setScans((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Failed to cancel scan");
    }
  };

  const handleSelectScan = async (scanId: number) => {
    try {
      const detail = await fetchScan(scanId);
      setActiveScan(detail);
      setOffset(0);
      setFilterScanId(scanId);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Failed to load scan details");
    }
  };

  const handleStatusUpdate = async (
    signalId: number,
    nextStatus: SignalStatus,
    dismissReason?: DismissReason | null
  ) => {
    try {
      const patchPayload: {
        status: SignalStatus;
        dismiss_reason?: DismissReason | null;
      } = { status: nextStatus };
      if (dismissReason !== undefined) {
        patchPayload.dismiss_reason = dismissReason;
      }
      await patchSignal(signalId, patchPayload);
      await loadSignals();
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Failed to update signal");
    }
  };

  const accountGroups = useMemo(() => {
    const groups = new Map<string, { label: string; maxConf: number; signals: SignalItem[] }>();
    for (const sig of signals) {
      const label = (sig.contact_company || sig.account_name || "Other Account").trim();
      const key = label.toLowerCase();
      let grp = groups.get(key);
      if (!grp) {
        grp = { label, maxConf: sig.confidence, signals: [] };
        groups.set(key, grp);
      }
      grp.signals.push(sig);
      if (sig.confidence > grp.maxConf) grp.maxConf = sig.confidence;
    }
    return Array.from(groups.values()).sort((a, b) => b.maxConf - a.maxConf);
  }, [signals]);

  const csvUrl = useMemo(
    () =>
      getSignalsCsvUrl({
        scanId: filterScanId,
        source: selectedSource,
        minConfidence,
        status: selectedStatus,
      }),
    [filterScanId, selectedSource, minConfidence, selectedStatus]
  );

  const rangeStart = totalSignals === 0 ? 0 : offset + 1;
  const rangeEnd = offset + signals.length;
  const currentPage = Math.floor(offset / PAGE_SIZE) + 1;
  const totalPages = Math.max(1, Math.ceil(totalSignals / PAGE_SIZE));

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      {/* Top Navbar */}
      <header className="sticky top-0 z-20 border-b border-slate-800/90 bg-slate-950/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl items-center justify-between px-4 py-3 sm:px-6">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-500/15 border border-emerald-500/30">
              <Radar className="h-4 w-4 text-emerald-400" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-base font-bold tracking-tight text-white">signal-watch</h1>
                <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-slate-400">
                  multi-source · pain-first
                </span>
              </div>
              <p className="text-[11px] text-slate-400">
                Multi-Source B2B Buying-Signal Discovery & Account Context Engine
              </p>
            </div>
          </div>

          <div className="flex items-center gap-3">
            <div className="flex items-center rounded-lg border border-slate-800 bg-slate-900 p-0.5">
              <button
                type="button"
                onClick={() => setActiveTab("signals")}
                className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1 text-xs font-medium transition-colors ${
                  activeTab === "signals"
                    ? "bg-slate-800 text-emerald-300 shadow-sm"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                <Radar className="h-3.5 w-3.5" />
                Signal Feed
              </button>
              <button
                type="button"
                onClick={() => setActiveTab("book")}
                className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1 text-xs font-medium transition-colors ${
                  activeTab === "book"
                    ? "bg-slate-800 text-cyan-300 shadow-sm"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                <Building2 className="h-3.5 w-3.5" />
                Book of Business
                <span className="rounded-full bg-slate-950 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                  {accountCount}
                </span>
              </button>
              <button
                type="button"
                onClick={() => setActiveTab("priorities")}
                className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1 text-xs font-medium transition-colors ${
                  activeTab === "priorities"
                    ? "bg-slate-800 text-amber-300 shadow-sm"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                <Award className="h-3.5 w-3.5" />
                Priorities
              </button>
            </div>

            <button
              type="button"
              onClick={() => void loadSignals()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-300 hover:border-slate-700 hover:text-white transition-colors"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${isLoadingSignals ? "animate-spin" : ""}`} />
              Refresh
            </button>
          </div>
        </div>
      </header>

      {/* Main 2-Column Layout */}
      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
        {health && (health.interrupted_scans_count ?? 0) > 0 && (
          <div className="mb-4 flex items-center justify-between rounded-xl border border-amber-500/40 bg-amber-950/30 px-4 py-2.5 text-xs text-amber-200">
            <span>
              {health.interrupted_scans_count} scan
              {health.interrupted_scans_count === 1 ? "" : "s"} interrupted by an earlier restart.
              Select an interrupted scan in Pipeline Progress to recover without duplicating completed
              provider runs.
            </span>
          </div>
        )}

        {bannerError && (
          <div className="mb-5 flex items-center justify-between rounded-xl border border-rose-500/40 bg-rose-950/40 px-4 py-3 text-xs text-rose-200">
            <span>{bannerError}</span>
            <button
              type="button"
              onClick={() => setBannerError(null)}
              className="ml-4 font-semibold text-rose-300 hover:text-white"
            >
              Dismiss
            </button>
          </div>
        )}

        {activeTab === "priorities" ? (
          <PrioritiesView />
        ) : activeTab === "book" ? (
          <BookOfBusinessView
            onAccountsChanged={(total) => setAccountCount(total)}
            onResearchAccounts={(selected) => {
              setPreselectedAccounts(selected);
              setActiveTab("signals");
            }}
          />
        ) : (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          {/* Left Sidebar */}
          <aside className="space-y-4 lg:col-span-4">
            <NewScanForm
              onSubmit={handleStartScan}
              isSubmitting={isSubmittingScan}
              health={health}
              preselectedAccounts={preselectedAccounts}
              onClearPreselected={() => setPreselectedAccounts([])}
            />
            <PipelineTracker
              activeScan={activeScan}
              recentScans={scans}
              onSelectScan={(id) => void handleSelectScan(id)}
              onRetryScan={handleRetryScan}
              onCancelScan={handleCancelScan}
              isRetrying={isRetryingScan}
            />
            <DiscoveryDrawer scan={activeScan} />
          </aside>

          {/* Main Signal Feed */}
          <section className="space-y-4 lg:col-span-8">
            <FilterBar
              scans={scans}
              selectedScanId={filterScanId}
              onScanChange={handleScanFilterChange}
              selectedSource={selectedSource}
              onSourceChange={handleSourceChange}
              viewMode={viewMode}
              onViewModeChange={setViewMode}
              minConfidence={minConfidence}
              onMinConfidenceChange={handleMinConfidenceChange}
              selectedStatus={selectedStatus}
              onStatusChange={handleStatusFilterChange}
              statusCounts={statusCounts}
              sourceCounts={sourceCounts}
              csvExportUrl={csvUrl}
            />

            {/* Pagination / Result Count Bar */}
            {totalSignals > 0 && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-slate-900/60 px-3.5 py-2 text-xs text-slate-400">
                <span>
                  Showing{" "}
                  <span className="font-mono font-semibold text-slate-200">
                    {rangeStart}–{rangeEnd}
                  </span>{" "}
                  of{" "}
                  <span className="font-mono font-semibold text-emerald-300">{totalSignals}</span>{" "}
                  matching signal{totalSignals === 1 ? "" : "s"}
                </span>

                {totalPages > 1 && (
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={offset === 0 || isLoadingSignals}
                      onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                      className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40 transition-colors"
                    >
                      <ChevronLeft className="h-3.5 w-3.5" />
                      Prev
                    </button>
                    <span className="font-mono text-[11px] text-slate-400">
                      Page {currentPage} / {totalPages}
                    </span>
                    <button
                      type="button"
                      disabled={!hasMore || isLoadingSignals}
                      onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                      className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40 transition-colors"
                    >
                      Next
                      <ChevronRight className="h-3.5 w-3.5" />
                    </button>
                  </div>
                )}
              </div>
            )}

            {signals.length === 0 ? (
              <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-900/40 px-6 py-16 text-center">
                <Inbox className="mb-3 h-9 w-9 text-slate-600" />
                <h3 className="text-sm font-semibold text-slate-300">
                  No signals match current filters
                </h3>
                <p className="mt-1 max-w-md text-xs text-slate-500">
                  {scans.length === 0
                    ? 'Click "Fill Sample (All 6)" and "Run Scan (Mock)" on the left to test all 6 signal sources at $0 spend.'
                    : "Try lowering Min Confidence, switching Source or Status filters, or launching a new multi-source scan."}
                </p>
              </div>
            ) : viewMode === "account" ? (
              <div className="space-y-4">
                {accountGroups.map((group) => (
                  <AccountSignalGroup
                    key={group.label}
                    accountName={group.label}
                    signals={group.signals}
                    onStatusUpdate={handleStatusUpdate}
                  />
                ))}
              </div>
            ) : (
              <div className="space-y-4">
                {signals.map((sig) => (
                  <SignalCard
                    key={sig.id}
                    signal={sig}
                    onStatusUpdate={handleStatusUpdate}
                  />
                ))}
              </div>
            )}

            {/* Bottom Pagination Controls for long pages */}
            {totalPages > 1 && signals.length > 0 && (
              <div className="flex items-center justify-between rounded-lg border border-slate-800/80 bg-slate-900/60 px-3.5 py-2 text-xs text-slate-400">
                <span className="font-mono text-[11px]">
                  Page {currentPage} of {totalPages}
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={offset === 0 || isLoadingSignals}
                    onClick={() => {
                      setOffset((prev) => Math.max(0, prev - PAGE_SIZE));
                      window.scrollTo({ top: 0, behavior: "smooth" });
                    }}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40 transition-colors"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                    Prev
                  </button>
                  <button
                    type="button"
                    disabled={!hasMore || isLoadingSignals}
                    onClick={() => {
                      setOffset((prev) => prev + PAGE_SIZE);
                      window.scrollTo({ top: 0, behavior: "smooth" });
                    }}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40 transition-colors"
                  >
                    Next
                    <ChevronRight className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            )}
          </section>
        </div>
        )}
      </main>
    </div>
  );
}
