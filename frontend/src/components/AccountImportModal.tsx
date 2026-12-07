import { useState, type ChangeEvent } from "react";
import { Upload, X, CheckCircle2, AlertTriangle, XCircle, FileSpreadsheet } from "lucide-react";
import { commitAccountsCsv, previewAccountsCsv } from "../api";
import type {
  CsvImportCommitResponse,
  CsvImportPreviewResponse,
  CsvImportResolution,
} from "../types";

interface AccountImportModalProps {
  onClose: () => void;
  onImported: () => Promise<void>;
}

const SAMPLE_CSV = `account_name,crm_id,domain,parent_account,industry,company_size,geography,owner,territory,known_technologies,notes
Academy Sports + Outdoors,SF-1001,academy.com,,Retail,20000+,Katy TX,Taylor Brooks,Texas,SAP;Snowflake,Expanding regional fulfillment centers
H-E-B,SF-1002,heb.com,,Grocery Retail,145000+,San Antonio TX,Taylor Brooks,Texas,Oracle;Databricks,Heavy warehouse automation investment
Sysco,SF-1003,sysco.com,,Foodservice Distribution,70000+,Houston TX,Jordan Lee,Texas,SAP ERP;Workday,Multi-ERP invoice reconciliation initiative`;

const MAPPABLE_FIELDS: { key: string; label: string; required?: boolean }[] = [
  { key: "canonical_name", label: "Account Name", required: true },
  { key: "crm_id", label: "CRM ID" },
  { key: "domain", label: "Domain" },
  { key: "parent_account_name", label: "Parent Account" },
  { key: "industry", label: "Industry" },
  { key: "company_size", label: "Company Size" },
  { key: "geography", label: "Geography" },
  { key: "owner", label: "Owner" },
  { key: "territory", label: "Territory" },
  { key: "known_technologies", label: "Known Technologies" },
  { key: "notes", label: "Notes" },
  { key: "business_context", label: "Business Context" },
  { key: "existing_relationships", label: "Existing Relationships" },
  { key: "opportunity_context", label: "Opportunity Context" },
  { key: "github_org", label: "GitHub Org" },
  { key: "sec_cik", label: "SEC CIK" },
  { key: "ticker", label: "Ticker" },
];

export function AccountImportModal({ onClose, onImported }: AccountImportModalProps) {
  const [csvText, setCsvText] = useState("");
  const [preview, setPreview] = useState<CsvImportPreviewResponse | null>(null);
  const [columnMapping, setColumnMapping] = useState<Record<string, string>>({});
  const [resolutions, setResolutions] = useState<Record<string, CsvImportResolution>>({});
  const [commitResult, setCommitResult] = useState<CsvImportCommitResponse | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runPreview = async (rawCsv: string, mappingOverride?: Record<string, string>) => {
    if (!rawCsv.trim()) {
      setError("Paste CSV text or upload a .csv file first.");
      return;
    }
    setError(null);
    setCommitResult(null);
    setIsLoading(true);
    try {
      const res = await previewAccountsCsv(rawCsv, mappingOverride);
      setPreview(res);
      setColumnMapping(res.column_mapping);
      // Reset resolutions for newly previewed rows
      const initialRes: Record<string, CsvImportResolution> = {};
      for (const row of res.rows) {
        if (row.action === "ambiguous") {
          initialRes[String(row.row_number)] = { action: "skip" };
        }
      }
      setResolutions(initialRes);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to preview CSV");
    } finally {
      setIsLoading(false);
    }
  };

  const handleFileUpload = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const text = typeof reader.result === "string" ? reader.result : "";
      setCsvText(text);
      void runPreview(text);
    };
    reader.readAsText(file);
  };

  const handleMappingChange = (fieldKey: string, headerVal: string) => {
    const next = { ...columnMapping, [fieldKey]: headerVal };
    setColumnMapping(next);
    if (csvText.trim()) {
      void runPreview(csvText, next);
    }
  };

  const handleCommit = async () => {
    if (!csvText.trim()) return;
    setError(null);
    setIsLoading(true);
    try {
      const res = await commitAccountsCsv(csvText, columnMapping, resolutions);
      setCommitResult(res);
      await onImported();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to commit CSV import");
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm">
      <div className="flex max-h-[90vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-slate-800 bg-slate-900 shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <FileSpreadsheet className="h-4 w-4 text-emerald-400" />
            <h2 className="text-sm font-semibold text-white">
              Import Book of Business (CSV)
            </h2>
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
        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          {error && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200">
              {error}
            </div>
          )}

          {commitResult && (
            <div className="rounded-lg border border-emerald-500/40 bg-emerald-950/30 p-3 text-xs text-emerald-200">
              <div className="flex items-center gap-1.5 font-semibold text-emerald-300">
                <CheckCircle2 className="h-4 w-4" />
                Import Completed
              </div>
              <p className="mt-1 text-slate-300">
                Created <span className="font-mono font-bold text-emerald-300">{commitResult.created_count}</span>{" "}
                · Updated <span className="font-mono font-bold text-cyan-300">{commitResult.updated_count}</span>{" "}
                · Skipped <span className="font-mono">{commitResult.skipped_count}</span>{" "}
                · Errors <span className="font-mono text-rose-300">{commitResult.error_count}</span>
              </p>
            </div>
          )}

          {/* Step 1: CSV Input */}
          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="text-xs font-semibold text-slate-200">
                1. Upload or Paste CSV
              </label>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    setCsvText(SAMPLE_CSV);
                    void runPreview(SAMPLE_CSV);
                  }}
                  className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] font-medium text-cyan-300 hover:bg-slate-800"
                >
                  Load Sample CSV
                </button>
                <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25">
                  <Upload className="h-3.5 w-3.5" />
                  Upload .csv
                  <input
                    type="file"
                    accept=".csv,text/csv"
                    onChange={handleFileUpload}
                    className="hidden"
                  />
                </label>
              </div>
            </div>
            <textarea
              rows={5}
              value={csvText}
              onChange={(e) => setCsvText(e.target.value)}
              placeholder="account_name,crm_id,domain,industry,owner,territory&#10;Academy Sports,SF-1001,academy.com,Retail,Taylor Brooks,Texas"
              className="w-full rounded-lg border border-slate-800 bg-slate-950 p-2.5 font-mono text-xs text-slate-200 placeholder-slate-600 focus:border-emerald-500 focus:outline-none"
            />
            <div className="flex justify-end">
              <button
                type="button"
                disabled={isLoading || !csvText.trim()}
                onClick={() => void runPreview(csvText)}
                className="rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25 disabled:opacity-40"
              >
                {isLoading ? "Validating..." : "Validate & Preview"}
              </button>
            </div>
          </div>

          {/* Step 2: Column Mapping */}
          {preview && preview.headers.length > 0 && (
            <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3.5">
              <h3 className="text-xs font-semibold text-slate-200">
                2. Column Mapping
              </h3>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                {MAPPABLE_FIELDS.map((field) => (
                  <div key={field.key} className="space-y-0.5">
                    <label className="text-[11px] text-slate-400">
                      {field.label}
                      {field.required && <span className="text-rose-400"> *</span>}
                    </label>
                    <select
                      value={columnMapping[field.key] || ""}
                      onChange={(e) => handleMappingChange(field.key, e.target.value)}
                      className="w-full rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
                    >
                      <option value="">— Ignore —</option>
                      {preview.headers.map((h) => (
                        <option key={h} value={h}>
                          {h}
                        </option>
                      ))}
                    </select>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Step 3: Row-level Preview, Validation Errors & Ambiguity Resolution */}
          {preview && (
            <div className="space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-semibold text-slate-200">
                  3. Preview & Ambiguity Review ({preview.summary.total_rows} rows)
                </h3>
                <div className="flex flex-wrap items-center gap-2 text-[11px]">
                  <span className="rounded bg-emerald-500/15 px-2 py-0.5 text-emerald-300">
                    Create: {preview.summary.to_create}
                  </span>
                  <span className="rounded bg-cyan-500/15 px-2 py-0.5 text-cyan-300">
                    Update: {preview.summary.to_update}
                  </span>
                  <span className="rounded bg-amber-500/15 px-2 py-0.5 text-amber-300">
                    Ambiguous: {preview.summary.ambiguous}
                  </span>
                  <span className="rounded bg-rose-500/15 px-2 py-0.5 text-rose-300">
                    Errors: {preview.summary.errors}
                  </span>
                </div>
              </div>

              <div className="max-h-72 overflow-y-auto rounded-lg border border-slate-800">
                <table className="w-full text-left text-xs">
                  <thead className="sticky top-0 bg-slate-950 text-[11px] text-slate-400">
                    <tr>
                      <th className="px-3 py-2">Row</th>
                      <th className="px-3 py-2">Account</th>
                      <th className="px-3 py-2">CRM / Domain</th>
                      <th className="px-3 py-2">Action / Resolution</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70 bg-slate-900/50">
                    {preview.rows.map((row) => (
                      <tr key={row.row_number} className="align-top">
                        <td className="px-3 py-2 font-mono text-slate-500">#{row.row_number}</td>
                        <td className="px-3 py-2">
                          <div className="font-medium text-slate-200">
                            {row.parsed.canonical_name || <span className="text-rose-400">(missing)</span>}
                          </div>
                          {row.errors.map((err, i) => (
                            <div key={i} className="mt-0.5 flex items-center gap-1 text-[11px] text-rose-300">
                              <XCircle className="h-3 w-3 shrink-0" />
                              <span>{err}</span>
                            </div>
                          ))}
                          {row.warnings.map((w, i) => (
                            <div key={i} className="mt-0.5 flex items-center gap-1 text-[11px] text-amber-300">
                              <AlertTriangle className="h-3 w-3 shrink-0" />
                              <span>{w}</span>
                            </div>
                          ))}
                        </td>
                        <td className="px-3 py-2 text-[11px] text-slate-400">
                          {row.parsed.crm_id && <div>CRM: {row.parsed.crm_id}</div>}
                          {row.parsed.domain && <div>{row.parsed.domain}</div>}
                        </td>
                        <td className="px-3 py-2">
                          {row.action === "create" && (
                            <span className="rounded bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-300">
                              Create New
                            </span>
                          )}
                          {row.action === "update" && row.matched_account && (
                            <span className="rounded bg-cyan-500/15 px-2 py-0.5 text-[11px] font-medium text-cyan-300">
                              Update #{row.matched_account.id} ({row.match_reason})
                            </span>
                          )}
                          {row.action === "error" && (
                            <span className="rounded bg-rose-500/15 px-2 py-0.5 text-[11px] font-medium text-rose-300">
                              Row Error (Skipped)
                            </span>
                          )}
                          {row.action === "ambiguous" && (
                            <select
                              value={
                                resolutions[String(row.row_number)]?.action === "update_existing"
                                  ? `update:${resolutions[String(row.row_number)]?.target_account_id}`
                                  : resolutions[String(row.row_number)]?.action || "skip"
                              }
                              onChange={(e) => {
                                const val = e.target.value;
                                if (val.startsWith("update:")) {
                                  setResolutions((prev) => ({
                                    ...prev,
                                    [String(row.row_number)]: {
                                      action: "update_existing",
                                      target_account_id: Number(val.split(":")[1]),
                                    },
                                  }));
                                } else {
                                  setResolutions((prev) => ({
                                    ...prev,
                                    [String(row.row_number)]: {
                                      action: val as "create_new" | "skip",
                                    },
                                  }));
                                }
                              }}
                              className="w-full rounded-md border border-amber-500/40 bg-slate-950 px-2 py-1 text-[11px] text-amber-200 focus:outline-none"
                            >
                              <option value="skip">Skip (do not merge)</option>
                              <option value="create_new">Create as separate new account</option>
                              {row.ambiguous_candidates.map((cand) => (
                                <option key={cand.id} value={`update:${cand.id}`}>
                                  Update existing #{cand.id} · {cand.canonical_name}
                                </option>
                              ))}
                            </select>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between border-t border-slate-800 px-5 py-3">
          <span className="text-[11px] text-slate-400">
            Re-importing matches deterministically by CRM ID, domain, or exact name. Similar names are never auto-merged.
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-300 hover:text-white"
            >
              Close
            </button>
            {preview && (
              <button
                type="button"
                disabled={isLoading}
                onClick={() => void handleCommit()}
                className="rounded-lg bg-emerald-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-40"
              >
                {isLoading ? "Importing..." : "Commit Import"}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
