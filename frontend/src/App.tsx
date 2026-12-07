import { useCallback, useEffect, useMemo, useState } from "react";
import { Radar, RefreshCw, Inbox } from "lucide-react";
import {
  createScan,
  fetchHealth,
  fetchScan,
  fetchScans,
  fetchSignals,
  getSignalsCsvUrl,
  patchSignal,
} from "./api";
import type {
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

export default function App() {
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [scans, setScans] = useState<ScanSummary[]>([]);
  const [activeScan, setActiveScan] = useState<ScanDetail | null>(null);

  // Signal Feed filters
  const [filterScanId, setFilterScanId] = useState<number | null>(null);
  const [selectedSource, setSelectedSource] = useState<SignalSource | "all">("all");
  const [viewMode, setViewMode] = useState<"account" | "flat">("account");
  const [minConfidence, setMinConfidence] = useState<number>(0.75);
  const [selectedStatus, setSelectedStatus] = useState<SignalStatus>("new");

  const [allMatchingSignals, setAllMatchingSignals] = useState<SignalItem[]>([]);
  const [isLoadingSignals, setIsLoadingSignals] = useState(false);
  const [isSubmittingScan, setIsSubmittingScan] = useState(false);
  const [bannerError, setBannerError] = useState<string | null>(null);

  const loadSignals = useCallback(async () => {
    setIsLoadingSignals(true);
    try {
      const items = await fetchSignals({
        scanId: filterScanId,
        minConfidence,
        status: "all",
      });
      setAllMatchingSignals(items);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Failed to load signals");
    } finally {
      setIsLoadingSignals(false);
    }
  }, [filterScanId, minConfidence]);

  const loadInitialState = useCallback(async () => {
    try {
      const [healthData, scanList] = await Promise.all([fetchHealth(), fetchScans()]);
      setHealth(healthData);
      setScans(scanList);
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
        if (updated.status === "completed" || updated.status === "failed") {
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

  const handleStartScan = async (payload: ScanCreatePayload) => {
    setBannerError(null);
    setIsSubmittingScan(true);
    try {
      const created = await createScan(payload);
      setActiveScan(created);
      setFilterScanId(created.id);
      setSelectedSource("all");
      setSelectedStatus("new");
      const updatedScans = await fetchScans();
      setScans(updatedScans);
      if (created.status === "completed") {
        await loadSignals();
      }
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Failed to start scan");
    } finally {
      setIsSubmittingScan(false);
    }
  };

  const handleSelectScan = async (scanId: number) => {
    try {
      const detail = await fetchScan(scanId);
      setActiveScan(detail);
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
      const updated = await patchSignal(signalId, patchPayload);
      setAllMatchingSignals((prev) => prev.map((s) => (s.id === signalId ? updated : s)));
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Failed to update signal");
    }
  };

  const sourceFilteredSignals = useMemo(
    () =>
      selectedSource === "all"
        ? allMatchingSignals
        : allMatchingSignals.filter((s) => s.source === selectedSource),
    [allMatchingSignals, selectedSource]
  );

  const statusCounts = useMemo(() => {
    const counts: Record<SignalStatus, number> = {
      new: 0,
      queued: 0,
      reviewed: 0,
      actioned: 0,
      dismissed: 0,
    };
    for (const sig of sourceFilteredSignals) {
      counts[sig.status] = (counts[sig.status] ?? 0) + 1;
    }
    return counts;
  }, [sourceFilteredSignals]);

  const sourceCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const sig of allMatchingSignals) {
      if (sig.status !== selectedStatus) continue;
      counts[sig.source] = (counts[sig.source] ?? 0) + 1;
    }
    return counts;
  }, [allMatchingSignals, selectedStatus]);

  const visibleSignals = useMemo(
    () => sourceFilteredSignals.filter((s) => s.status === selectedStatus),
    [sourceFilteredSignals, selectedStatus]
  );

  const accountGroups = useMemo(() => {
    const groups = new Map<string, { label: string; maxConf: number; signals: SignalItem[] }>();
    for (const sig of visibleSignals) {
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
  }, [visibleSignals]);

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

          <button
            type="button"
            onClick={() => void loadSignals()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-300 hover:border-slate-700 hover:text-white transition-colors"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isLoadingSignals ? "animate-spin" : ""}`} />
            Refresh Feed
          </button>
        </div>
      </header>

      {/* Main 2-Column Layout */}
      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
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

        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          {/* Left Sidebar */}
          <aside className="space-y-4 lg:col-span-4">
            <NewScanForm
              onSubmit={handleStartScan}
              isSubmitting={isSubmittingScan}
              health={health}
            />
            <PipelineTracker
              activeScan={activeScan}
              recentScans={scans}
              onSelectScan={(id) => void handleSelectScan(id)}
            />
            <DiscoveryDrawer scan={activeScan} />
          </aside>

          {/* Main Signal Feed */}
          <section className="space-y-4 lg:col-span-8">
            <FilterBar
              scans={scans}
              selectedScanId={filterScanId}
              onScanChange={(id) => setFilterScanId(id)}
              selectedSource={selectedSource}
              onSourceChange={setSelectedSource}
              viewMode={viewMode}
              onViewModeChange={setViewMode}
              minConfidence={minConfidence}
              onMinConfidenceChange={setMinConfidence}
              selectedStatus={selectedStatus}
              onStatusChange={setSelectedStatus}
              statusCounts={statusCounts}
              sourceCounts={sourceCounts}
              csvExportUrl={csvUrl}
            />

            {visibleSignals.length === 0 ? (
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
                {visibleSignals.map((sig) => (
                  <SignalCard
                    key={sig.id}
                    signal={sig}
                    onStatusUpdate={handleStatusUpdate}
                  />
                ))}
              </div>
            )}
          </section>
        </div>
      </main>
    </div>
  );
}
