"""Persistent Book of Business service: Accounts, CSV Import, Coverage, Evidence & Product Profiles."""

from __future__ import annotations

import csv
import difflib
import io
import json
import re
import sqlite3
import uuid
from typing import Any, Optional

from app.config import ALL_SOURCES, SCORING_VERSION
from app.db import get_db, utc_now_iso
from app.migrations import (
    compute_content_hash,
    normalize_company_key,
    normalize_domain_value,
)

# Supported canonical account import fields and common CSV header aliases
IMPORT_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "canonical_name": (
        "account_name",
        "account",
        "company",
        "company_name",
        "canonical_name",
        "name",
        "organization",
        "org_name",
    ),
    "crm_id": ("crm_id", "account_id", "salesforce_id", "sfdc_id", "hubspot_id", "external_id"),
    "domain": ("domain", "website", "company_domain", "url", "web_domain"),
    "parent_account_name": ("parent_account", "parent_account_name", "parent_company", "parent"),
    "industry": ("industry", "sector", "vertical"),
    "company_size": ("company_size", "employees", "employee_count", "size", "headcount"),
    "geography": ("geography", "location", "region", "hq", "headquarters", "country", "state"),
    "business_context": ("business_context", "description", "summary", "context"),
    "known_technologies": ("known_technologies", "technologies", "tech_stack", "incumbents", "stack"),
    "owner": ("owner", "account_owner", "ae", "rep", "owner_name"),
    "territory": ("territory", "segment", "pod", "patch"),
    "notes": ("notes", "account_notes", "comments"),
    "existing_relationships": ("existing_relationships", "relationships", "warm_paths"),
    "opportunity_context": ("opportunity_context", "opportunity", "open_opportunity", "pipeline_context"),
    "github_org": ("github_org", "github", "github_slug"),
    "sec_cik": ("sec_cik", "cik"),
    "ticker": ("ticker", "stock_ticker", "symbol"),
}

VALID_COVERAGE_STATUSES = {
    "pending",
    "running",
    "succeeded",
    "empty",
    "failed",
    "skipped",
    "unavailable",
}


def _safe_json(raw: Any, fallback: Any) -> Any:
    if not raw:
        return fallback
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _normalize_technologies(raw: Any, *, default_source: str = "manual") -> list[dict[str, Any]]:
    """Normalizes technology list (structured dicts or semicolon/comma-separated strings)."""
    now = utc_now_iso()
    if not raw:
        return []
    items: list[dict[str, Any]] = []
    if isinstance(raw, str):
        parts = [p.strip() for p in re.split(r"[;|,]", raw) if p and p.strip()]
        for p in parts:
            items.append({"name": p, "category": None, "source": default_source, "verified_at": now})
        return items
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, str) and entry.strip():
                items.append(
                    {"name": entry.strip(), "category": None, "source": default_source, "verified_at": now}
                )
            elif isinstance(entry, dict) and str(entry.get("name") or "").strip():
                items.append(
                    {
                        "name": str(entry["name"]).strip(),
                        "category": str(entry.get("category") or "").strip() or None,
                        "source": str(entry.get("source") or default_source).strip(),
                        "verified_at": str(entry.get("verified_at") or now).strip(),
                    }
                )
    return items


def _hydrate_account(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    aid = int(row["id"])
    parent_name: Optional[str] = None
    if row["parent_account_id"] is not None:
        p_row = conn.execute(
            "SELECT canonical_name FROM accounts WHERE id = ?",
            (int(row["parent_account_id"]),),
        ).fetchone()
        if p_row:
            parent_name = str(p_row["canonical_name"])

    sub_row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM accounts WHERE parent_account_id = ?",
        (aid,),
    ).fetchone()
    subsidiary_count = int(sub_row["cnt"]) if sub_row else 0

    ev_row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM evidence WHERE account_id = ?",
        (aid,),
    ).fetchone()
    evidence_count = int(ev_row["cnt"]) if ev_row else 0

    sig_row = conn.execute(
        "SELECT COUNT(*) AS cnt, MAX(assessed_at) AS latest_at FROM assessments WHERE account_id = ? AND is_relevant = 1",
        (aid,),
    ).fetchone()
    signal_count = int(sig_row["cnt"]) if sig_row else 0
    latest_signal_at = sig_row["latest_at"] if sig_row else None

    ppl_row = conn.execute(
        "SELECT COUNT(DISTINCT person_id) AS cnt FROM person_affiliations WHERE account_id = ?",
        (aid,),
    ).fetchone()
    people_count = int(ppl_row["cnt"]) if ppl_row else 0

    cov_rows = conn.execute(
        "SELECT * FROM account_source_coverage WHERE account_id = ?",
        (aid,),
    ).fetchall()
    coverage: dict[str, dict[str, Any]] = {
        src: {
            "source": src,
            "status": "pending",
            "last_scan_id": None,
            "last_researched_at": None,
            "last_signal_at": None,
            "items_found": 0,
            "last_error": None,
            "warnings": [],
        }
        for src in ALL_SOURCES
    }
    last_researched_at: Optional[str] = None
    for cr in cov_rows:
        src = str(cr["source"])
        ts = cr["last_researched_at"]
        if ts and (last_researched_at is None or str(ts) > last_researched_at):
            last_researched_at = str(ts)
        coverage[src] = {
            "source": src,
            "status": str(cr["status"]),
            "last_scan_id": cr["last_scan_id"],
            "last_researched_at": ts,
            "last_signal_at": cr["last_signal_at"],
            "items_found": int(cr["items_found"] or 0),
            "last_error": cr["last_error"],
            "warnings": _safe_json(cr["warnings_json"], []),
        }

    return {
        "id": aid,
        "account_uid": str(row["account_uid"]),
        "crm_id": row["crm_id"],
        "original_name": str(row["original_name"]),
        "canonical_name": str(row["canonical_name"]),
        "domain": row["domain"],
        "source_identifiers": _safe_json(row["source_identifiers_json"], {}),
        "parent_account_id": row["parent_account_id"],
        "parent_account_name": parent_name,
        "subsidiary_count": subsidiary_count,
        "industry": row["industry"],
        "company_size": row["company_size"],
        "geography": row["geography"],
        "business_context": row["business_context"],
        "known_technologies": _safe_json(row["known_technologies_json"], []),
        "owner": row["owner"],
        "territory": row["territory"],
        "notes": row["notes"],
        "existing_relationships": row["existing_relationships"],
        "opportunity_context": row["opportunity_context"],
        "match_status": str(row["match_status"] or "resolved"),
        "ambiguity_notes": row["ambiguity_notes"],
        "coverage": coverage,
        "last_researched_at": last_researched_at,
        "latest_signal_at": latest_signal_at,
        "signal_count": signal_count,
        "evidence_count": evidence_count,
        "people_count": people_count,
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _name_similarity(a_key: str, b_key: str) -> float:
    if not a_key or not b_key:
        return 0.0
    if a_key == b_key:
        return 1.0
    seq_ratio = difflib.SequenceMatcher(None, a_key, b_key).ratio()
    a_tokens = set(a_key.split())
    b_tokens = set(b_key.split())
    # Prefix/subset check (e.g. "academy" vs "academy sports outdoors", "acme" vs "acme logistics")
    if a_tokens and b_tokens and (a_tokens.issubset(b_tokens) or b_tokens.issubset(a_tokens)):
        shorter = min(len(a_key), len(b_key))
        if shorter >= 4:
            return max(seq_ratio, 0.82)
    return seq_ratio


def classify_account_match(
    conn: sqlite3.Connection,
    *,
    canonical_name: str,
    crm_id: Optional[str] = None,
    domain: Optional[str] = None,
) -> dict[str, Any]:
    """
    Determines whether an incoming account record is:
    - `exact`: unambiguous match via crm_id, domain, or exact canonical name
    - `ambiguous`: conflicting identifiers OR similar-but-not-identical existing names
                   (NEVER auto-merged solely on similar names!)
    - `new`: no exact or similar match found
    """
    clean_crm = (crm_id or "").strip() or None
    norm_domain = normalize_domain_value(domain)
    norm_key = normalize_company_key(canonical_name)

    crm_row = (
        conn.execute(
            "SELECT * FROM accounts WHERE LOWER(crm_id) = LOWER(?)", (clean_crm,)
        ).fetchone()
        if clean_crm
        else None
    )
    domain_row = (
        conn.execute(
            "SELECT * FROM accounts WHERE LOWER(domain) = LOWER(?)", (norm_domain,)
        ).fetchone()
        if norm_domain
        else None
    )

    # Conflict between CRM ID and domain -> explicit ambiguity
    if crm_row and domain_row and int(crm_row["id"]) != int(domain_row["id"]):
        return {
            "kind": "ambiguous",
            "reason": "CRM ID and domain match two different existing accounts",
            "matched": None,
            "candidates": [
                {
                    "id": int(crm_row["id"]),
                    "canonical_name": str(crm_row["canonical_name"]),
                    "domain": crm_row["domain"],
                    "crm_id": crm_row["crm_id"],
                    "reason": "Matched CRM ID",
                    "similarity": 1.0,
                },
                {
                    "id": int(domain_row["id"]),
                    "canonical_name": str(domain_row["canonical_name"]),
                    "domain": domain_row["domain"],
                    "crm_id": domain_row["crm_id"],
                    "reason": "Matched domain",
                    "similarity": 1.0,
                },
            ],
        }

    if crm_row:
        return {
            "kind": "exact",
            "reason": "exact_crm_id",
            "matched": dict(crm_row),
            "candidates": [],
        }

    if domain_row:
        # If existing domain account already has a DIFFERENT CRM ID, flag ambiguity
        if clean_crm and domain_row["crm_id"] and str(domain_row["crm_id"]).lower() != clean_crm.lower():
            return {
                "kind": "ambiguous",
                "reason": "Domain matches existing account with a different CRM ID",
                "matched": None,
                "candidates": [
                    {
                        "id": int(domain_row["id"]),
                        "canonical_name": str(domain_row["canonical_name"]),
                        "domain": domain_row["domain"],
                        "crm_id": domain_row["crm_id"],
                        "reason": "Domain match with differing CRM ID",
                        "similarity": 1.0,
                    }
                ],
            }
        return {
            "kind": "exact",
            "reason": "exact_domain",
            "matched": dict(domain_row),
            "candidates": [],
        }

    # Exact normalized name match (safe only when unique and no conflicting CRM ID / domain)
    exact_name_rows = (
        conn.execute(
            "SELECT * FROM accounts WHERE normalized_name_key = ?", (norm_key,)
        ).fetchall()
        if norm_key
        else []
    )
    if len(exact_name_rows) == 1:
        only = exact_name_rows[0]
        conflicting_crm = bool(
            clean_crm and only["crm_id"] and str(only["crm_id"]).lower() != clean_crm.lower()
        )
        conflicting_domain = bool(
            norm_domain and only["domain"] and str(only["domain"]).lower() != norm_domain.lower()
        )
        if conflicting_crm or conflicting_domain:
            return {
                "kind": "ambiguous",
                "reason": "Exact name matches existing account with different CRM ID or domain",
                "matched": None,
                "candidates": [
                    {
                        "id": int(only["id"]),
                        "canonical_name": str(only["canonical_name"]),
                        "domain": only["domain"],
                        "crm_id": only["crm_id"],
                        "reason": "Same name, different domain/CRM ID",
                        "similarity": 1.0,
                    }
                ],
            }
        return {
            "kind": "exact",
            "reason": "exact_name",
            "matched": dict(only),
            "candidates": [],
        }

    if len(exact_name_rows) > 1:
        return {
            "kind": "ambiguous",
            "reason": "Multiple existing accounts share this normalized name",
            "matched": None,
            "candidates": [
                {
                    "id": int(r["id"]),
                    "canonical_name": str(r["canonical_name"]),
                    "domain": r["domain"],
                    "crm_id": r["crm_id"],
                    "reason": "Duplicate normalized name",
                    "similarity": 1.0,
                }
                for r in exact_name_rows
            ],
        }

    # Similar-name ambiguity check — NEVER auto-merge!
    similar_candidates: list[dict[str, Any]] = []
    if norm_key:
        all_rows = conn.execute(
            "SELECT id, canonical_name, normalized_name_key, domain, crm_id FROM accounts"
        ).fetchall()
        for r in all_rows:
            sim = _name_similarity(norm_key, str(r["normalized_name_key"] or ""))
            if sim >= 0.78:
                similar_candidates.append(
                    {
                        "id": int(r["id"]),
                        "canonical_name": str(r["canonical_name"]),
                        "domain": r["domain"],
                        "crm_id": r["crm_id"],
                        "reason": f"Similar name ({int(round(sim * 100))}% match) — review required",
                        "similarity": round(sim, 3),
                    }
                )
    if similar_candidates:
        similar_candidates.sort(key=lambda c: c["similarity"], reverse=True)
        return {
            "kind": "ambiguous",
            "reason": "Similar company name found in Book of Business (no automatic merge)",
            "matched": None,
            "candidates": similar_candidates[:5],
        }

    return {"kind": "new", "reason": None, "matched": None, "candidates": []}


# ---------------------------------------------------------------------------
# Account CRUD
# ---------------------------------------------------------------------------


def create_account(payload: dict[str, Any]) -> dict[str, Any]:
    now = utc_now_iso()
    canonical = str(payload.get("canonical_name") or payload.get("original_name") or "").strip()
    if not canonical:
        raise ValueError("canonical_name is required.")
    original = str(payload.get("original_name") or canonical).strip()
    norm_key = normalize_company_key(canonical)
    crm_id = str(payload.get("crm_id") or "").strip() or None
    domain = normalize_domain_value(payload.get("domain"))
    source_ids = payload.get("source_identifiers") or {}
    techs = _normalize_technologies(payload.get("known_technologies"))

    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO accounts (
                account_uid, crm_id, original_name, canonical_name, normalized_name_key,
                domain, source_identifiers_json, parent_account_id, industry, company_size,
                geography, business_context, known_technologies_json, owner, territory,
                notes, existing_relationships, opportunity_context, match_status,
                ambiguity_notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                crm_id,
                original,
                canonical,
                norm_key,
                domain,
                json.dumps(source_ids),
                payload.get("parent_account_id"),
                (payload.get("industry") or "").strip() or None,
                (payload.get("company_size") or "").strip() or None,
                (payload.get("geography") or "").strip() or None,
                (payload.get("business_context") or "").strip() or None,
                json.dumps(techs),
                (payload.get("owner") or "").strip() or None,
                (payload.get("territory") or "").strip() or None,
                (payload.get("notes") or "").strip() or None,
                (payload.get("existing_relationships") or "").strip() or None,
                (payload.get("opportunity_context") or "").strip() or None,
                str(payload.get("match_status") or "resolved"),
                (payload.get("ambiguity_notes") or "").strip() or None,
                now,
                now,
            ),
        )
        aid = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM accounts WHERE id = ?", (aid,)).fetchone()
        assert row is not None
        return _hydrate_account(conn, row)


def get_account(account_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not row:
            return None
        return _hydrate_account(conn, row)


def list_accounts(
    *,
    search: Optional[str] = None,
    territory: Optional[str] = None,
    owner: Optional[str] = None,
    match_status: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if search and search.strip():
        like = f"%{search.strip()}%"
        clauses.append(
            "(LOWER(canonical_name) LIKE LOWER(?) OR LOWER(original_name) LIKE LOWER(?) "
            "OR LOWER(COALESCE(domain, '')) LIKE LOWER(?) OR LOWER(COALESCE(crm_id, '')) LIKE LOWER(?))"
        )
        params.extend([like, like, like, like])
    if territory and territory.strip():
        clauses.append("LOWER(COALESCE(territory, '')) = LOWER(?)")
        params.append(territory.strip())
    if owner and owner.strip():
        clauses.append("LOWER(COALESCE(owner, '')) = LOWER(?)")
        params.append(owner.strip())
    if match_status and match_status.strip():
        clauses.append("match_status = ?")
        params.append(match_status.strip())

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    safe_limit = max(1, min(500, limit))
    safe_offset = max(0, offset)

    with get_db() as conn:
        total_row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM accounts {where_sql}", params
        ).fetchone()
        total = int(total_row["cnt"]) if total_row else 0

        rows = conn.execute(
            f"SELECT * FROM accounts {where_sql} ORDER BY canonical_name COLLATE NOCASE ASC, id ASC LIMIT ? OFFSET ?",
            [*params, safe_limit, safe_offset],
        ).fetchall()
        items = [_hydrate_account(conn, r) for r in rows]

    return {
        "items": items,
        "total": total,
        "limit": safe_limit,
        "offset": safe_offset,
        "has_more": (safe_offset + len(items)) < total,
    }


def update_account(account_id: int, patch: dict[str, Any]) -> Optional[dict[str, Any]]:
    now = utc_now_iso()
    with get_db() as conn:
        existing = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not existing:
            return None

        assignments: list[str] = ["updated_at = ?"]
        params: list[Any] = [now]

        if "canonical_name" in patch and patch["canonical_name"]:
            canon = str(patch["canonical_name"]).strip()
            assignments.append("canonical_name = ?")
            params.append(canon)
            assignments.append("normalized_name_key = ?")
            params.append(normalize_company_key(canon))

        if "original_name" in patch and patch["original_name"]:
            assignments.append("original_name = ?")
            params.append(str(patch["original_name"]).strip())

        if "crm_id" in patch:
            assignments.append("crm_id = ?")
            params.append(str(patch["crm_id"]).strip() if patch["crm_id"] else None)

        if "domain" in patch:
            assignments.append("domain = ?")
            params.append(normalize_domain_value(patch["domain"]))

        if "source_identifiers" in patch and patch["source_identifiers"] is not None:
            merged_ids = dict(_safe_json(existing["source_identifiers_json"], {}))
            for k, v in dict(patch["source_identifiers"]).items():
                if v is None or str(v).strip() == "":
                    merged_ids.pop(k, None)
                else:
                    merged_ids[k] = str(v).strip()
            assignments.append("source_identifiers_json = ?")
            params.append(json.dumps(merged_ids))

        if "parent_account_id" in patch:
            pid = patch["parent_account_id"]
            if pid == account_id:
                raise ValueError("An account cannot be its own parent.")
            assignments.append("parent_account_id = ?")
            params.append(pid)

        for str_col in (
            "industry",
            "company_size",
            "geography",
            "business_context",
            "owner",
            "territory",
            "notes",
            "existing_relationships",
            "opportunity_context",
            "match_status",
            "ambiguity_notes",
        ):
            if str_col in patch:
                val = patch[str_col]
                assignments.append(f"{str_col} = ?")
                params.append(str(val).strip() if isinstance(val, str) and val.strip() else None)

        if "known_technologies" in patch and patch["known_technologies"] is not None:
            techs = _normalize_technologies(patch["known_technologies"])
            assignments.append("known_technologies_json = ?")
            params.append(json.dumps(techs))

        params.append(account_id)
        conn.execute(
            f"UPDATE accounts SET {', '.join(assignments)} WHERE id = ?",
            params,
        )
        updated = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        return _hydrate_account(conn, updated) if updated else None


def delete_account(account_id: int) -> bool:
    with get_db() as conn:
        cur = conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# CSV Import: Column Mapping, Validation, Preview & Idempotent Commit
# ---------------------------------------------------------------------------


def suggest_column_mapping(headers: list[str]) -> dict[str, str]:
    """Maps canonical field names -> detected CSV column headers automatically."""
    norm_headers = {re.sub(r"[^a-z0-9]+", "_", h.strip().lower()).strip("_"): h for h in headers if h}
    mapping: dict[str, str] = {}
    for field_name, aliases in IMPORT_FIELD_ALIASES.items():
        for alias in aliases:
            if alias in norm_headers:
                mapping[field_name] = norm_headers[alias]
                break
    return mapping


def _parse_csv_text(csv_text: str) -> tuple[list[str], list[dict[str, str]]]:
    cleaned = (csv_text or "").lstrip("\ufeff").strip()
    if not cleaned:
        return [], []
    reader = csv.DictReader(io.StringIO(cleaned))
    headers = [h.strip() for h in (reader.fieldnames or []) if h and h.strip()]
    rows: list[dict[str, str]] = []
    for raw_row in reader:
        cleaned_row = {
            (k.strip() if isinstance(k, str) else ""): (v.strip() if isinstance(v, str) else "")
            for k, v in raw_row.items()
            if k is not None
        }
        if any(cleaned_row.values()):
            rows.append(cleaned_row)
    return headers, rows


def _extract_mapped_row(raw_row: dict[str, str], mapping: dict[str, str]) -> dict[str, Any]:
    def _val(field: str) -> str:
        col = mapping.get(field)
        if not col:
            return ""
        return (raw_row.get(col) or "").strip()

    raw_domain = _val("domain")
    source_ids: dict[str, str] = {}
    if _val("github_org"):
        source_ids["github_org"] = _val("github_org")
    if _val("sec_cik"):
        source_ids["sec_cik"] = _val("sec_cik")
    if _val("ticker"):
        source_ids["ticker"] = _val("ticker").upper()

    return {
        "canonical_name": _val("canonical_name"),
        "original_name": _val("canonical_name"),
        "crm_id": _val("crm_id") or None,
        "raw_domain": raw_domain or None,
        "domain": normalize_domain_value(raw_domain) if raw_domain else None,
        "parent_account_name": _val("parent_account_name") or None,
        "industry": _val("industry") or None,
        "company_size": _val("company_size") or None,
        "geography": _val("geography") or None,
        "business_context": _val("business_context") or None,
        "known_technologies": _normalize_technologies(_val("known_technologies"), default_source="csv_import"),
        "owner": _val("owner") or None,
        "territory": _val("territory") or None,
        "notes": _val("notes") or None,
        "existing_relationships": _val("existing_relationships") or None,
        "opportunity_context": _val("opportunity_context") or None,
        "source_identifiers": source_ids,
    }


def preview_csv_import(
    csv_text: str,
    *,
    column_mapping: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """
    Validates a CSV file with explicit column mapping, row-level errors, and
    non-auto-merging ambiguity detection. Performs ZERO writes.
    """
    headers, raw_rows = _parse_csv_text(csv_text)
    auto_map = suggest_column_mapping(headers)
    effective_mapping = dict(auto_map)
    if column_mapping:
        for field_name, col_name in column_mapping.items():
            if col_name and col_name in headers:
                effective_mapping[field_name] = col_name
            elif col_name == "":
                effective_mapping.pop(field_name, None)

    preview_rows: list[dict[str, Any]] = []
    seen_crms: set[str] = set()
    seen_domains: set[str] = set()
    summary = {"total_rows": len(raw_rows), "to_create": 0, "to_update": 0, "ambiguous": 0, "errors": 0}

    with get_db() as conn:
        for idx, raw_row in enumerate(raw_rows, start=1):
            parsed = _extract_mapped_row(raw_row, effective_mapping)
            errors: list[str] = []
            warnings: list[str] = []

            if not parsed["canonical_name"]:
                errors.append("Missing required company / account name.")
            if parsed["raw_domain"] and not parsed["domain"]:
                errors.append(f"Invalid domain format: '{parsed['raw_domain']}'.")

            if parsed["crm_id"]:
                ck = parsed["crm_id"].lower()
                if ck in seen_crms:
                    errors.append(f"Duplicate CRM ID '{parsed['crm_id']}' within this CSV file.")
                seen_crms.add(ck)

            if parsed["domain"]:
                dk = parsed["domain"].lower()
                if dk in seen_domains:
                    errors.append(f"Duplicate domain '{parsed['domain']}' within this CSV file.")
                seen_domains.add(dk)

            if errors:
                summary["errors"] += 1
                preview_rows.append(
                    {
                        "row_number": idx,
                        "action": "error",
                        "errors": errors,
                        "warnings": warnings,
                        "matched_account": None,
                        "match_reason": None,
                        "ambiguous_candidates": [],
                        "parsed": parsed,
                    }
                )
                continue

            match = classify_account_match(
                conn,
                canonical_name=parsed["canonical_name"],
                crm_id=parsed["crm_id"],
                domain=parsed["domain"],
            )
            if match["kind"] == "exact" and match["matched"]:
                summary["to_update"] += 1
                m = match["matched"]
                preview_rows.append(
                    {
                        "row_number": idx,
                        "action": "update",
                        "errors": [],
                        "warnings": warnings,
                        "matched_account": {
                            "id": int(m["id"]),
                            "canonical_name": str(m["canonical_name"]),
                            "domain": m["domain"],
                            "crm_id": m["crm_id"],
                        },
                        "match_reason": match["reason"],
                        "ambiguous_candidates": [],
                        "parsed": parsed,
                    }
                )
            elif match["kind"] == "ambiguous":
                summary["ambiguous"] += 1
                warnings.append(match["reason"] or "Ambiguous match requires explicit choice.")
                preview_rows.append(
                    {
                        "row_number": idx,
                        "action": "ambiguous",
                        "errors": [],
                        "warnings": warnings,
                        "matched_account": None,
                        "match_reason": match["reason"],
                        "ambiguous_candidates": match["candidates"],
                        "parsed": parsed,
                    }
                )
            else:
                summary["to_create"] += 1
                preview_rows.append(
                    {
                        "row_number": idx,
                        "action": "create",
                        "errors": [],
                        "warnings": warnings,
                        "matched_account": None,
                        "match_reason": None,
                        "ambiguous_candidates": [],
                        "parsed": parsed,
                    }
                )

    return {
        "headers": headers,
        "column_mapping": effective_mapping,
        "summary": summary,
        "rows": preview_rows,
    }


def _merge_account_update_in_tx(
    conn: sqlite3.Connection,
    account_id: int,
    parsed: dict[str, Any],
    now: str,
) -> None:
    existing = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not existing:
        raise ValueError(f"Target account {account_id} not found.")

    merged_source_ids = dict(_safe_json(existing["source_identifiers_json"], {}))
    for k, v in (parsed.get("source_identifiers") or {}).items():
        if v:
            merged_source_ids[k] = v

    existing_techs = _safe_json(existing["known_technologies_json"], [])
    by_tech = {str(t.get("name", "")).lower(): t for t in existing_techs if isinstance(t, dict)}
    for t in parsed.get("known_technologies") or []:
        key = str(t.get("name", "")).lower()
        if key:
            by_tech[key] = t
    merged_techs = list(by_tech.values())

    # Update non-empty imported attributes while preserving existing data when CSV cell is blank
    canon = parsed["canonical_name"] or str(existing["canonical_name"])
    conn.execute(
        """
        UPDATE accounts
        SET crm_id = COALESCE(?, crm_id),
            canonical_name = ?,
            normalized_name_key = ?,
            domain = COALESCE(?, domain),
            source_identifiers_json = ?,
            industry = COALESCE(?, industry),
            company_size = COALESCE(?, company_size),
            geography = COALESCE(?, geography),
            business_context = COALESCE(?, business_context),
            known_technologies_json = ?,
            owner = COALESCE(?, owner),
            territory = COALESCE(?, territory),
            notes = COALESCE(?, notes),
            existing_relationships = COALESCE(?, existing_relationships),
            opportunity_context = COALESCE(?, opportunity_context),
            match_status = 'resolved',
            updated_at = ?
        WHERE id = ?
        """,
        (
            parsed.get("crm_id"),
            canon,
            normalize_company_key(canon),
            parsed.get("domain"),
            json.dumps(merged_source_ids),
            parsed.get("industry"),
            parsed.get("company_size"),
            parsed.get("geography"),
            parsed.get("business_context"),
            json.dumps(merged_techs),
            parsed.get("owner"),
            parsed.get("territory"),
            parsed.get("notes"),
            parsed.get("existing_relationships"),
            parsed.get("opportunity_context"),
            now,
            account_id,
        ),
    )


def commit_csv_import(
    csv_text: str,
    *,
    column_mapping: Optional[dict[str, str]] = None,
    resolutions: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    """
    Executes an idempotent CSV import into `accounts`.
    Ambiguous rows are NEVER auto-merged; they require an explicit entry in `resolutions`
    (`create_new`, `update_existing` + `target_account_id`, or `skip`).
    """
    preview = preview_csv_import(csv_text, column_mapping=column_mapping)
    res_map = resolutions or {}
    now = utc_now_iso()

    created_ids: list[int] = []
    updated_ids: list[int] = []
    skipped_rows: list[int] = []
    unresolved_ambiguous: list[dict[str, Any]] = []
    row_errors: list[dict[str, Any]] = []
    pending_parent_links: list[tuple[int, str]] = []

    with get_db() as conn:
        for row in preview["rows"]:
            rnum = int(row["row_number"])
            action = row["action"]
            parsed = row["parsed"]

            if action == "error":
                row_errors.append({"row_number": rnum, "errors": row["errors"]})
                continue

            if action == "ambiguous":
                choice = res_map.get(str(rnum)) or res_map.get(rnum)  # type: ignore[arg-type]
                if not choice:
                    unresolved_ambiguous.append(
                        {
                            "row_number": rnum,
                            "canonical_name": parsed["canonical_name"],
                            "reason": row["match_reason"],
                            "candidates": row["ambiguous_candidates"],
                        }
                    )
                    continue
                chosen_action = str(choice.get("action") or "skip")
                if chosen_action == "skip":
                    skipped_rows.append(rnum)
                    continue
                if chosen_action == "update_existing":
                    target_id = choice.get("target_account_id")
                    if not target_id:
                        row_errors.append(
                            {"row_number": rnum, "errors": ["target_account_id required for update_existing."]}
                        )
                        continue
                    try:
                        _merge_account_update_in_tx(conn, int(target_id), parsed, now)
                        updated_ids.append(int(target_id))
                        if parsed.get("parent_account_name"):
                            pending_parent_links.append((int(target_id), parsed["parent_account_name"]))
                    except Exception as exc:
                        row_errors.append({"row_number": rnum, "errors": [str(exc)]})
                    continue
                if chosen_action == "create_new":
                    action = "create"
                else:
                    skipped_rows.append(rnum)
                    continue

            if action == "update" and row.get("matched_account"):
                target_id = int(row["matched_account"]["id"])
                try:
                    _merge_account_update_in_tx(conn, target_id, parsed, now)
                    updated_ids.append(target_id)
                    if parsed.get("parent_account_name"):
                        pending_parent_links.append((target_id, parsed["parent_account_name"]))
                except Exception as exc:
                    row_errors.append({"row_number": rnum, "errors": [str(exc)]})
                continue

            if action == "create":
                try:
                    cur = conn.execute(
                        """
                        INSERT INTO accounts (
                            account_uid, crm_id, original_name, canonical_name, normalized_name_key,
                            domain, source_identifiers_json, industry, company_size, geography,
                            business_context, known_technologies_json, owner, territory, notes,
                            existing_relationships, opportunity_context, match_status,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'resolved', ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            parsed.get("crm_id"),
                            parsed["original_name"],
                            parsed["canonical_name"],
                            normalize_company_key(parsed["canonical_name"]),
                            parsed.get("domain"),
                            json.dumps(parsed.get("source_identifiers") or {}),
                            parsed.get("industry"),
                            parsed.get("company_size"),
                            parsed.get("geography"),
                            parsed.get("business_context"),
                            json.dumps(parsed.get("known_technologies") or []),
                            parsed.get("owner"),
                            parsed.get("territory"),
                            parsed.get("notes"),
                            parsed.get("existing_relationships"),
                            parsed.get("opportunity_context"),
                            now,
                            now,
                        ),
                    )
                    new_id = int(cur.lastrowid)
                    created_ids.append(new_id)
                    if parsed.get("parent_account_name"):
                        pending_parent_links.append((new_id, parsed["parent_account_name"]))
                except Exception as exc:
                    row_errors.append({"row_number": rnum, "errors": [str(exc)]})

        # Second pass: resolve parent/subsidiary links cleanly by exact normalized name
        for child_id, parent_name in pending_parent_links:
            p_key = normalize_company_key(parent_name)
            if not p_key:
                continue
            p_row = conn.execute(
                "SELECT id FROM accounts WHERE normalized_name_key = ? AND id != ? LIMIT 1",
                (p_key, child_id),
            ).fetchone()
            if p_row:
                conn.execute(
                    "UPDATE accounts SET parent_account_id = ?, updated_at = ? WHERE id = ?",
                    (int(p_row["id"]), now, child_id),
                )

    return {
        "created_count": len(created_ids),
        "updated_count": len(updated_ids),
        "skipped_count": len(skipped_rows),
        "unresolved_ambiguous_count": len(unresolved_ambiguous),
        "error_count": len(row_errors),
        "created_ids": created_ids,
        "updated_ids": updated_ids,
        "unresolved_ambiguous": unresolved_ambiguous,
        "row_errors": row_errors,
    }


# ---------------------------------------------------------------------------
# Scan <-> Book of Business Coverage, Evidence & Assessments Sync
# ---------------------------------------------------------------------------


def link_scan_accounts(scan_id: int, account_ids: list[int]) -> list[dict[str, Any]]:
    """Links durable accounts to a scan and marks their enabled sources ready."""
    if not account_ids:
        return []
    linked: list[dict[str, Any]] = []
    with get_db() as conn:
        for aid in dict.fromkeys(int(x) for x in account_ids):
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (aid,)).fetchone()
            if not row:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO scan_accounts (scan_id, account_id) VALUES (?, ?)",
                (scan_id, aid),
            )
            linked.append(dict(row))
    return linked


def get_scan_linked_accounts(scan_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT a.* FROM accounts a
            JOIN scan_accounts sa ON sa.account_id = a.id
            WHERE sa.scan_id = ?
            ORDER BY a.id ASC
            """,
            (scan_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def _resolve_account_id_in_tx(
    conn: sqlite3.Connection,
    *,
    company_name: Optional[str],
    linked_accounts: list[dict[str, Any]],
) -> Optional[int]:
    if not company_name:
        return linked_accounts[0]["id"] if len(linked_accounts) == 1 else None
    key = normalize_company_key(company_name)
    if not key:
        return None
    # Check linked accounts first (exact normalized match)
    for acct in linked_accounts:
        if str(acct.get("normalized_name_key") or "") == key:
            return int(acct["id"])
    # Exact normalized match against any durable account
    row = conn.execute(
        "SELECT id FROM accounts WHERE normalized_name_key = ? ORDER BY id ASC LIMIT 1",
        (key,),
    ).fetchone()
    return int(row["id"]) if row else None


def mark_account_coverage_running(scan_id: int, sources: list[str]) -> None:
    """Marks per-account source coverage as 'running' when a scan starts collecting."""
    now = utc_now_iso()
    with get_db() as conn:
        acct_rows = conn.execute(
            "SELECT account_id FROM scan_accounts WHERE scan_id = ?",
            (scan_id,),
        ).fetchall()
        for r in acct_rows:
            aid = int(r["account_id"])
            for src in sources:
                conn.execute(
                    """
                    INSERT INTO account_source_coverage (
                        account_id, source, status, last_scan_id, updated_at
                    ) VALUES (?, ?, 'running', ?, ?)
                    ON CONFLICT(account_id, source) DO UPDATE SET
                        status = 'running',
                        last_scan_id = excluded.last_scan_id,
                        updated_at = excluded.updated_at
                    """,
                    (aid, src, scan_id, now),
                )


def sync_scan_outcomes_to_book_of_business(
    scan_id: int,
    *,
    source_results: dict[str, dict[str, Any]],
    pitch_fingerprint: Optional[str] = None,
    scoring_version: str = SCORING_VERSION,
    product_profile_id: Optional[int] = None,
) -> None:
    """
    Synchronizes a scan's collected activities, contacts, signals, and per-source
    outcomes into the normalized Phase 2 entities (`evidence`, `people`,
    `person_affiliations`, `assessments`, and `account_source_coverage`).
    """
    now = utc_now_iso()
    with get_db() as conn:
        linked = [
            dict(r)
            for r in conn.execute(
                """
                SELECT a.* FROM accounts a
                JOIN scan_accounts sa ON sa.account_id = a.id
                WHERE sa.scan_id = ?
                """,
                (scan_id,),
            ).fetchall()
        ]

        # 1. Sync people & affiliations from scan's contacts
        contact_to_person: dict[int, int] = {}
        contact_to_account: dict[int, Optional[int]] = {}
        contacts = conn.execute(
            "SELECT * FROM contacts WHERE scan_id = ? ORDER BY id ASC", (scan_id,)
        ).fetchall()
        for c in contacts:
            cid = int(c["id"])
            aid = _resolve_account_id_in_tx(conn, company_name=c["company"], linked_accounts=linked)
            contact_to_account[cid] = aid
            clean_url = (c["linkedin_url"] or "").strip()
            clean_name = (c["name"] or "").strip()
            pid: Optional[int] = None
            if clean_url:
                prow = conn.execute(
                    "SELECT id FROM people WHERE LOWER(linkedin_url) = LOWER(?)", (clean_url,)
                ).fetchone()
                if prow:
                    pid = int(prow["id"])
            if pid is None and (clean_name or clean_url):
                cur = conn.execute(
                    """
                    INSERT INTO people (
                        person_uid, full_name, linkedin_url, location,
                        identity_sources_json, verified_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        clean_name or "Unknown Contact",
                        clean_url or None,
                        (c["location"] or "").strip() or None,
                        json.dumps(["linkedin"] if clean_url else ["scan_contact"]),
                        now if c["enriched"] else None,
                        now,
                        now,
                    ),
                )
                pid = int(cur.lastrowid)
            if pid is not None:
                contact_to_person[cid] = pid
                existing_aff = conn.execute(
                    """
                    SELECT id FROM person_affiliations
                    WHERE person_id = ? AND COALESCE(account_id, -1) = COALESCE(?, -1)
                      AND COALESCE(LOWER(title), '') = COALESCE(LOWER(?), '')
                    LIMIT 1
                    """,
                    (pid, aid, c["title"] or ""),
                ).fetchone()
                if not existing_aff:
                    conn.execute(
                        """
                        INSERT INTO person_affiliations (
                            person_id, account_id, company_name, title, is_current,
                            verification_status, source, verified_at, created_at
                        ) VALUES (?, ?, ?, ?, 1, ?, 'linkedin', ?, ?)
                        """,
                        (
                            pid,
                            aid,
                            (c["company"] or "").strip() or None,
                            (c["title"] or "").strip() or None,
                            "verified" if c["enriched"] else "inferred",
                            now if c["enriched"] else None,
                            now,
                        ),
                    )

        # 2. Sync evidence & assessments from this scan's signals + activities
        sig_rows = conn.execute(
            """
            SELECT sig.*, a.contact_id, a.source AS act_source, a.scope AS act_scope,
                   a.account_name AS act_account_name, a.item_title, a.activity_type,
                   a.text AS act_text, a.parent_post_text, a.post_url, a.published_at, a.fetched_at
            FROM signals sig
            JOIN activities a ON a.urn = sig.activity_urn
            WHERE sig.scan_id = ?
            """,
            (scan_id,),
        ).fetchall()

        per_account_source_hits: dict[tuple[int, str], int] = {}
        for sr in sig_rows:
            urn = str(sr["activity_urn"])
            cid = sr["contact_id"]
            pid = contact_to_person.get(int(cid)) if cid is not None else None
            acct_name = sr["act_account_name"] or sr["inferred_company"]
            aid = contact_to_account.get(int(cid)) if cid is not None else None
            if aid is None:
                aid = _resolve_account_id_in_tx(conn, company_name=acct_name, linked_accounts=linked)

            src = str(sr["source"] or sr["act_source"] or "linkedin")
            chash = compute_content_hash(str(sr["act_text"] or ""), str(sr["post_url"] or ""))
            provenance = {
                "external_urn": urn,
                "scan_id": scan_id,
                "source": src,
                "activity_type": sr["activity_type"],
            }
            conn.execute(
                """
                INSERT INTO evidence (
                    external_urn, source, scope, activity_type, account_id, person_id,
                    attributed_account_name, source_url, title, raw_text, parent_text,
                    published_at, retrieved_at, content_hash, provenance_json,
                    attribution_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(external_urn) DO UPDATE SET
                    account_id = COALESCE(evidence.account_id, excluded.account_id),
                    person_id = COALESCE(evidence.person_id, excluded.person_id),
                    retrieved_at = excluded.retrieved_at
                """,
                (
                    urn,
                    src,
                    str(sr["scope"] or sr["act_scope"] or "person"),
                    str(sr["activity_type"]),
                    aid,
                    pid,
                    str(acct_name) if acct_name else None,
                    str(sr["post_url"]),
                    sr["item_title"],
                    str(sr["act_text"]),
                    sr["parent_post_text"],
                    sr["published_at"],
                    sr["fetched_at"] or now,
                    chash,
                    json.dumps(provenance),
                    "verified" if aid is not None else "inferred",
                    sr["fetched_at"] or now,
                ),
            )
            ev_row = conn.execute(
                "SELECT id FROM evidence WHERE external_urn = ?", (urn,)
            ).fetchone()
            ev_id = int(ev_row["id"]) if ev_row else None

            conn.execute(
                """
                INSERT OR IGNORE INTO assessments (
                    scan_id, account_id, person_id, product_profile_id, legacy_signal_id,
                    pitch_fingerprint, evidence_ids_json, scoring_method, scoring_version,
                    is_relevant, confidence, signal_type, reasoning, evidence_quote,
                    quote_verified, suggested_angle, linkedin_note, status,
                    dismiss_reason, agent_notes, assessed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'llm_classifier', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    scan_id,
                    aid,
                    pid,
                    product_profile_id,
                    sr["id"],
                    sr["pitch_fingerprint"] or pitch_fingerprint,
                    json.dumps([ev_id] if ev_id else []),
                    sr["scoring_version"] or scoring_version,
                    sr["is_relevant"],
                    sr["confidence"],
                    sr["signal_type"],
                    sr["reasoning"] or "",
                    sr["evidence_quote"],
                    sr["quote_verified"],
                    sr["suggested_angle"],
                    sr["linkedin_note"] or "",
                    sr["status"],
                    sr["dismiss_reason"],
                    sr["agent_notes"],
                    sr["created_at"] or now,
                ),
            )

            if aid is not None:
                per_account_source_hits[(aid, src)] = per_account_source_hits.get((aid, src), 0) + 1

        # 3. Update per-account source coverage & freshness for ALL linked accounts (even those with 0 signals!)
        for acct in linked:
            aid = int(acct["id"])
            for src, outcome in source_results.items():
                raw_status = str(outcome.get("status") or "empty")
                if raw_status not in VALID_COVERAGE_STATUSES:
                    raw_status = "empty"
                hits = per_account_source_hits.get((aid, src), 0)
                acct_status = raw_status
                if raw_status == "succeeded" and hits == 0 and len(linked) > 1:
                    # Source succeeded overall, with 0 specific hits on this account
                    acct_status = "empty"
                conn.execute(
                    """
                    INSERT INTO account_source_coverage (
                        account_id, source, status, last_scan_id, last_researched_at,
                        last_signal_at, items_found, last_error, warnings_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id, source) DO UPDATE SET
                        status = excluded.status,
                        last_scan_id = excluded.last_scan_id,
                        last_researched_at = excluded.last_researched_at,
                        last_signal_at = COALESCE(excluded.last_signal_at, account_source_coverage.last_signal_at),
                        items_found = excluded.items_found,
                        last_error = excluded.last_error,
                        warnings_json = excluded.warnings_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        aid,
                        src,
                        acct_status,
                        scan_id,
                        now,
                        now if hits > 0 else None,
                        hits if hits > 0 else int(outcome.get("items_collected", 0)) if len(linked) == 1 else 0,
                        outcome.get("error"),
                        json.dumps(outcome.get("warnings") or []),
                        now,
                    ),
                )


def list_account_evidence(account_id: int, limit: int = 100) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM evidence
            WHERE account_id = ?
            ORDER BY COALESCE(published_at, retrieved_at) DESC, id DESC
            LIMIT ?
            """,
            (account_id, limit),
        ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "external_urn": str(r["external_urn"]),
                "source": str(r["source"]),
                "scope": str(r["scope"]),
                "activity_type": str(r["activity_type"]),
                "account_id": r["account_id"],
                "person_id": r["person_id"],
                "attributed_account_name": r["attributed_account_name"],
                "source_url": str(r["source_url"]),
                "title": r["title"],
                "raw_text": str(r["raw_text"]),
                "published_at": r["published_at"],
                "retrieved_at": str(r["retrieved_at"]),
                "content_hash": str(r["content_hash"]),
                "provenance": _safe_json(r["provenance_json"], {}),
                "attribution_status": str(r["attribution_status"]),
            }
            for r in rows
        ]


def list_account_assessments(account_id: int, limit: int = 100) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM assessments
            WHERE account_id = ?
            ORDER BY confidence DESC, id DESC
            LIMIT ?
            """,
            (account_id, limit),
        ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "scan_id": r["scan_id"],
                "account_id": r["account_id"],
                "person_id": r["person_id"],
                "product_profile_id": r["product_profile_id"],
                "legacy_signal_id": r["legacy_signal_id"],
                "pitch_fingerprint": r["pitch_fingerprint"],
                "evidence_ids": _safe_json(r["evidence_ids_json"], []),
                "scoring_method": str(r["scoring_method"]),
                "scoring_version": str(r["scoring_version"]),
                "is_relevant": bool(r["is_relevant"]),
                "confidence": float(r["confidence"]),
                "signal_type": str(r["signal_type"]),
                "reasoning": str(r["reasoning"]),
                "uncertainty": r["uncertainty"],
                "evidence_quote": str(r["evidence_quote"]),
                "quote_verified": bool(r["quote_verified"]),
                "suggested_angle": str(r["suggested_angle"]),
                "linkedin_note": str(r["linkedin_note"]),
                "status": str(r["status"]),
                "dismiss_reason": r["dismiss_reason"],
                "agent_notes": r["agent_notes"],
                "assessed_at": str(r["assessed_at"]),
            }
            for r in rows
        ]


# ---------------------------------------------------------------------------
# Product / Use-Case Profiles CRUD
# ---------------------------------------------------------------------------


def _row_to_profile(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    return {
        "id": int(row["id"]),
        "name": str(row["name"]),
        "pitch_or_pain": str(row["pitch_or_pain"]),
        "target_problems": _safe_json(row["target_problems_json"], []),
        "target_personas": _safe_json(row["target_personas_json"], []),
        "customer_examples": _safe_json(row["customer_examples_json"], []),
        "approved_proof_points": (
            _safe_json(row["approved_proof_points_json"], [])
            if "approved_proof_points_json" in keys
            else []
        ),
        "differentiators": _safe_json(row["differentiators_json"], []),
        "implementation_constraints": (
            _safe_json(row["implementation_constraints_json"], [])
            if "implementation_constraints_json" in keys
            else []
        ),
        "disqualifiers": _safe_json(row["disqualifiers_json"], []),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def list_product_profiles() -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM product_profiles ORDER BY name COLLATE NOCASE ASC").fetchall()
        return [_row_to_profile(r) for r in rows]


def create_product_profile(payload: dict[str, Any]) -> dict[str, Any]:
    now = utc_now_iso()
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO product_profiles (
                name, pitch_or_pain, target_problems_json, target_personas_json,
                customer_examples_json, approved_proof_points_json,
                differentiators_json, implementation_constraints_json,
                disqualifiers_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(payload["name"]).strip(),
                str(payload["pitch_or_pain"]).strip(),
                json.dumps(payload.get("target_problems") or []),
                json.dumps(payload.get("target_personas") or []),
                json.dumps(payload.get("customer_examples") or []),
                json.dumps(payload.get("approved_proof_points") or []),
                json.dumps(payload.get("differentiators") or []),
                json.dumps(payload.get("implementation_constraints") or []),
                json.dumps(payload.get("disqualifiers") or []),
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM product_profiles WHERE id = ?", (int(cur.lastrowid),)).fetchone()
        assert row is not None
        return _row_to_profile(row)


def update_product_profile(profile_id: int, patch: dict[str, Any]) -> Optional[dict[str, Any]]:
    now = utc_now_iso()
    with get_db() as conn:
        existing = conn.execute("SELECT * FROM product_profiles WHERE id = ?", (profile_id,)).fetchone()
        if not existing:
            return None
        assignments = ["updated_at = ?"]
        params: list[Any] = [now]
        for text_col in ("name", "pitch_or_pain"):
            if text_col in patch and patch[text_col]:
                assignments.append(f"{text_col} = ?")
                params.append(str(patch[text_col]).strip())
        for json_col, field_name in (
            ("target_problems_json", "target_problems"),
            ("target_personas_json", "target_personas"),
            ("customer_examples_json", "customer_examples"),
            ("approved_proof_points_json", "approved_proof_points"),
            ("differentiators_json", "differentiators"),
            ("implementation_constraints_json", "implementation_constraints"),
            ("disqualifiers_json", "disqualifiers"),
        ):
            if field_name in patch and patch[field_name] is not None:
                assignments.append(f"{json_col} = ?")
                params.append(json.dumps(patch[field_name]))
        params.append(profile_id)
        conn.execute(
            f"UPDATE product_profiles SET {', '.join(assignments)} WHERE id = ?",
            params,
        )
        updated = conn.execute("SELECT * FROM product_profiles WHERE id = ?", (profile_id,)).fetchone()
        return _row_to_profile(updated) if updated else None


def get_product_profile(profile_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM product_profiles WHERE id = ?", (profile_id,)).fetchone()
        return _row_to_profile(row) if row else None


def delete_product_profile(profile_id: int) -> bool:
    with get_db() as conn:
        cur = conn.execute("DELETE FROM product_profiles WHERE id = ?", (profile_id,))
        return cur.rowcount > 0
