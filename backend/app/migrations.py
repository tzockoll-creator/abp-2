"""Versioned, repeatable SQLite migrations for signal-watch (Phase 2+ Book of Business).

Design guarantees:
- Every migration is tracked in `schema_migrations(version, name, applied_at)`.
- Re-running `apply_migrations(conn)` on an already-migrated database is a safe no-op.
- Legacy tables (`scans`, `contacts`, `activities`, `signals`) and all historical rows,
  workflow statuses, agent_notes, and dismiss_reasons are preserved intact.
- Populated legacy databases are idempotently backfilled into durable `accounts`,
  `people`, `evidence`, `assessments`, and `account_source_coverage`.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_json(raw: Any, fallback: Any) -> Any:
    if not raw:
        return fallback
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def normalize_company_key(name: str) -> str:
    """Canonical lowercase key for exact matching (strips legal suffixes and extra punctuation)."""
    cleaned = (name or "").strip().lower()
    cleaned = re.sub(
        r",?\s+\b(llc|inc\.?|corp\.?|corporation|ltd\.?|limited|lp|llp|co\.?|holdings?)\b\.?$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"[^a-z0-9\s&+]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def normalize_domain_value(domain: str | None) -> str | None:
    if not domain:
        return None
    cleaned = domain.strip().lower()
    for prefix in ("https://", "http://", "www."):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    cleaned = cleaned.split("/")[0].split("?")[0].strip().rstrip(".")
    if not cleaned or "." not in cleaned:
        return None
    return cleaned


def compute_content_hash(text: str, source_url: str = "") -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    payload = f"{norm}|{(source_url or '').strip().lower()}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


PHASE2_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);

-- 1. Durable Accounts (independent of scans)
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_uid TEXT NOT NULL UNIQUE,
    crm_id TEXT,
    original_name TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    normalized_name_key TEXT NOT NULL,
    domain TEXT,
    source_identifiers_json TEXT NOT NULL DEFAULT '{}',
    parent_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    industry TEXT,
    company_size TEXT,
    geography TEXT,
    business_context TEXT,
    known_technologies_json TEXT NOT NULL DEFAULT '[]',
    owner TEXT,
    territory TEXT,
    notes TEXT,
    existing_relationships TEXT,
    opportunity_context TEXT,
    match_status TEXT NOT NULL DEFAULT 'resolved' CHECK (match_status IN ('resolved', 'ambiguous', 'unverified')),
    ambiguity_notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_crm_id_unique
    ON accounts(LOWER(crm_id)) WHERE crm_id IS NOT NULL AND TRIM(crm_id) != '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_domain_unique
    ON accounts(LOWER(domain)) WHERE domain IS NOT NULL AND TRIM(domain) != '';
CREATE INDEX IF NOT EXISTS idx_accounts_norm_name ON accounts(normalized_name_key);
CREATE INDEX IF NOT EXISTS idx_accounts_parent ON accounts(parent_account_id);

-- 2. Durable People & Account Affiliations
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_uid TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    linkedin_url TEXT,
    email TEXT,
    email_verification_status TEXT NOT NULL DEFAULT 'unverified',
    location TEXT,
    identity_sources_json TEXT NOT NULL DEFAULT '[]',
    verified_at TEXT,
    uncertainty_notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_people_linkedin_unique
    ON people(LOWER(linkedin_url)) WHERE linkedin_url IS NOT NULL AND TRIM(linkedin_url) != '';

CREATE TABLE IF NOT EXISTS person_affiliations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    company_name TEXT,
    title TEXT,
    role_category TEXT,
    is_current INTEGER NOT NULL DEFAULT 1,
    verification_status TEXT NOT NULL DEFAULT 'inferred',
    source TEXT NOT NULL DEFAULT 'linkedin',
    verified_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_affiliations_person ON person_affiliations(person_id);
CREATE INDEX IF NOT EXISTS idx_affiliations_account ON person_affiliations(account_id);

-- 3. Product / Use-Case Profiles (reusable across scans & assessments)
CREATE TABLE IF NOT EXISTS product_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    pitch_or_pain TEXT NOT NULL,
    target_problems_json TEXT NOT NULL DEFAULT '[]',
    target_personas_json TEXT NOT NULL DEFAULT '[]',
    customer_examples_json TEXT NOT NULL DEFAULT '[]',
    differentiators_json TEXT NOT NULL DEFAULT '[]',
    disqualifiers_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 4. Evidence (separate from interpretation)
CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_urn TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL DEFAULT 'linkedin',
    scope TEXT NOT NULL DEFAULT 'person',
    activity_type TEXT NOT NULL DEFAULT 'post',
    account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    person_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    attributed_account_name TEXT,
    source_url TEXT NOT NULL,
    title TEXT,
    raw_text TEXT NOT NULL,
    parent_text TEXT,
    published_at TEXT,
    retrieved_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    attribution_status TEXT NOT NULL DEFAULT 'inferred' CHECK (attribution_status IN ('verified', 'inferred', 'unverified')),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_evidence_account ON evidence(account_id);
CREATE INDEX IF NOT EXISTS idx_evidence_person ON evidence(person_id);
CREATE INDEX IF NOT EXISTS idx_evidence_content_hash ON evidence(content_hash);
CREATE INDEX IF NOT EXISTS idx_evidence_source ON evidence(source);

-- 5. Assessments (interpretation separate from raw evidence)
CREATE TABLE IF NOT EXISTS assessments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id INTEGER REFERENCES scans(id) ON DELETE SET NULL,
    account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    person_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    product_profile_id INTEGER REFERENCES product_profiles(id) ON DELETE SET NULL,
    legacy_signal_id INTEGER UNIQUE REFERENCES signals(id) ON DELETE CASCADE,
    pitch_fingerprint TEXT,
    evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    scoring_method TEXT NOT NULL DEFAULT 'llm_classifier',
    scoring_version TEXT NOT NULL DEFAULT 'v2',
    is_relevant INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 0.0,
    signal_type TEXT NOT NULL DEFAULT '',
    reasoning TEXT NOT NULL DEFAULT '',
    uncertainty TEXT,
    evidence_quote TEXT NOT NULL DEFAULT '',
    quote_verified INTEGER NOT NULL DEFAULT 1,
    suggested_angle TEXT NOT NULL DEFAULT '',
    linkedin_note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'queued', 'reviewed', 'actioned', 'dismissed')),
    dismiss_reason TEXT,
    agent_notes TEXT,
    assessed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_assessments_account ON assessments(account_id);
CREATE INDEX IF NOT EXISTS idx_assessments_scan ON assessments(scan_id);
CREATE INDEX IF NOT EXISTS idx_assessments_status ON assessments(status, confidence DESC);

-- 6. Initiatives / Opportunity Hypotheses
CREATE TABLE IF NOT EXISTS initiatives (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    product_profile_id INTEGER REFERENCES product_profiles(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'hypothesis',
    confidence REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_initiatives_account ON initiatives(account_id);

-- 7. Scan <-> Account Links & Per-Account Source Coverage / Freshness
CREATE TABLE IF NOT EXISTS scan_accounts (
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    PRIMARY KEY (scan_id, account_id)
);

CREATE TABLE IF NOT EXISTS account_source_coverage (
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (
        status IN ('pending', 'running', 'succeeded', 'empty', 'failed', 'skipped', 'unavailable')
    ),
    last_scan_id INTEGER REFERENCES scans(id) ON DELETE SET NULL,
    last_researched_at TEXT,
    last_signal_at TEXT,
    items_found INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account_id, source)
);

CREATE INDEX IF NOT EXISTS idx_coverage_account ON account_source_coverage(account_id);

-- 8. Relationships & Outcomes
CREATE TABLE IF NOT EXISTS relationships_outcomes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    person_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    outcome_type TEXT NOT NULL,
    notes TEXT,
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_outcomes_account ON relationships_outcomes(account_id);
"""


def _find_or_create_account_for_backfill(
    conn: sqlite3.Connection,
    name: str,
    *,
    domain: str | None = None,
    territory: str | None = None,
    now: str,
) -> int | None:
    clean_name = (name or "").strip()
    if not clean_name:
        return None
    # Skip synthetic group labels like "Texas (3 accounts)" or "Market-Wide"
    low = clean_name.lower()
    if (
        low.startswith("market-wide")
        or low.startswith("book of business")
        or re.search(r"\(\d+\s+accounts?\)$", low)
    ):
        return None

    norm_domain = normalize_domain_value(domain)
    norm_key = normalize_company_key(clean_name)
    if not norm_key:
        return None

    if norm_domain:
        row = conn.execute(
            "SELECT id FROM accounts WHERE LOWER(domain) = LOWER(?)",
            (norm_domain,),
        ).fetchone()
        if row:
            return int(row["id"])

    row = conn.execute(
        "SELECT id FROM accounts WHERE normalized_name_key = ? ORDER BY id ASC LIMIT 1",
        (norm_key,),
    ).fetchone()
    if row:
        return int(row["id"])

    cur = conn.execute(
        """
        INSERT INTO accounts (
            account_uid, original_name, canonical_name, normalized_name_key,
            domain, territory, match_status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'resolved', ?, ?)
        """,
        (
            str(uuid.uuid4()),
            clean_name,
            clean_name,
            norm_key,
            norm_domain,
            territory,
            now,
            now,
        ),
    )
    return int(cur.lastrowid)


def _find_or_create_person_for_backfill(
    conn: sqlite3.Connection,
    *,
    name: str,
    linkedin_url: str,
    title: str,
    company: str | None,
    location: str | None,
    account_id: int | None,
    enriched: bool,
    now: str,
) -> int | None:
    clean_name = (name or "").strip()
    clean_url = (linkedin_url or "").strip()
    if not clean_name and not clean_url:
        return None

    person_id: int | None = None
    if clean_url:
        row = conn.execute(
            "SELECT id FROM people WHERE LOWER(linkedin_url) = LOWER(?)",
            (clean_url,),
        ).fetchone()
        if row:
            person_id = int(row["id"])

    if person_id is None and clean_name:
        row = conn.execute(
            "SELECT id FROM people WHERE LOWER(full_name) = LOWER(?) AND (linkedin_url IS NULL OR linkedin_url = '') LIMIT 1",
            (clean_name,),
        ).fetchone()
        if row:
            person_id = int(row["id"])

    if person_id is None:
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
                (location or "").strip() or None,
                json.dumps(["linkedin"] if clean_url else ["legacy_contact"]),
                now if enriched else None,
                now,
                now,
            ),
        )
        person_id = int(cur.lastrowid)

    # Ensure affiliation row exists
    existing_aff = conn.execute(
        """
        SELECT id FROM person_affiliations
        WHERE person_id = ? AND COALESCE(account_id, -1) = COALESCE(?, -1)
          AND COALESCE(LOWER(title), '') = COALESCE(LOWER(?), '')
        LIMIT 1
        """,
        (person_id, account_id, title or ""),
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
                person_id,
                account_id,
                (company or "").strip() or None,
                (title or "").strip() or None,
                "verified" if enriched else "inferred",
                now if enriched else None,
                now,
            ),
        )
    return person_id


def _migration_001_phase2_book_of_business(conn: sqlite3.Connection) -> None:
    """Creates Phase 2 conceptual entities and backfills populated legacy databases safely."""
    conn.executescript(PHASE2_TABLES_SQL)
    now = _utc_now()

    # 1. Backfill durable accounts from historical scans
    scans = conn.execute("SELECT * FROM scans ORDER BY id ASC").fetchall()
    scan_domain_by_id: dict[int, str | None] = {}
    for sc in scans:
        scan_id = int(sc["id"])
        keys = set(sc.keys())
        domain = sc["account_domain"] if "account_domain" in keys else None
        territory = sc["territory_or_focus"] if "territory_or_focus" in keys else None
        scan_domain_by_id[scan_id] = domain
        targets = _safe_json(sc["target_accounts_json"] if "target_accounts_json" in keys else "[]", [])
        if not targets and sc["account_name"]:
            targets = [sc["account_name"]]

        acct_ids: list[int] = []
        for t in targets:
            single_domain = domain if len(targets) == 1 else None
            aid = _find_or_create_account_for_backfill(
                conn,
                str(t),
                domain=single_domain,
                territory=territory,
                now=sc["created_at"] or now,
            )
            if aid is not None:
                acct_ids.append(aid)
                conn.execute(
                    "INSERT OR IGNORE INTO scan_accounts (scan_id, account_id) VALUES (?, ?)",
                    (scan_id, aid),
                )

        # Backfill per-account source coverage from scan stats
        stats = _safe_json(sc["stats_json"] if "stats_json" in keys else "{}", {})
        src_results = stats.get("source_results") if isinstance(stats, dict) else None
        enabled_sources = _safe_json(
            sc["enabled_sources_json"] if "enabled_sources_json" in keys else '["linkedin"]',
            ["linkedin"],
        )
        for aid in acct_ids:
            for src in enabled_sources:
                sr = (src_results or {}).get(src) if isinstance(src_results, dict) else None
                if isinstance(sr, dict):
                    cov_status = str(sr.get("status") or "succeeded")
                    items_found = int(sr.get("items_collected") or 0)
                    last_err = sr.get("error")
                    warns = sr.get("warnings") or []
                else:
                    sc_status = str(sc["status"])
                    cov_status = (
                        "succeeded"
                        if sc_status == "completed"
                        else "failed"
                        if sc_status == "failed"
                        else "running"
                        if sc_status == "running"
                        else "pending"
                    )
                    items_found = int((stats.get("source_counts") or {}).get(src, 0)) if isinstance(stats, dict) else 0
                    last_err = sc["error_message"] if cov_status == "failed" else None
                    warns = []
                if cov_status not in ("pending", "running", "succeeded", "empty", "failed", "skipped", "unavailable"):
                    cov_status = "succeeded"
                conn.execute(
                    """
                    INSERT INTO account_source_coverage (
                        account_id, source, status, last_scan_id, last_researched_at,
                        items_found, last_error, warnings_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id, source) DO UPDATE SET
                        status = excluded.status,
                        last_scan_id = excluded.last_scan_id,
                        last_researched_at = excluded.last_researched_at,
                        items_found = excluded.items_found,
                        last_error = excluded.last_error,
                        warnings_json = excluded.warnings_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        aid,
                        src,
                        cov_status,
                        scan_id,
                        sc["created_at"] or now,
                        items_found,
                        last_err,
                        json.dumps(warns),
                        now,
                    ),
                )

    # 2. Backfill durable people & affiliations from legacy contacts
    contact_to_person: dict[int, int] = {}
    contact_to_account: dict[int, int | None] = {}
    contacts = conn.execute("SELECT * FROM contacts ORDER BY id ASC").fetchall()
    for c in contacts:
        ckeys = set(c.keys())
        comp = c["company"] if "company" in ckeys else None
        aid = (
            _find_or_create_account_for_backfill(conn, str(comp), now=now)
            if comp
            else None
        )
        pid = _find_or_create_person_for_backfill(
            conn,
            name=str(c["name"] or ""),
            linkedin_url=str(c["linkedin_url"] or ""),
            title=str(c["title"] or ""),
            company=str(comp) if comp else None,
            location=str(c["location"]) if "location" in ckeys and c["location"] else None,
            account_id=aid,
            enriched=bool(c["enriched"]) if "enriched" in ckeys else False,
            now=now,
        )
        cid = int(c["id"])
        if pid is not None:
            contact_to_person[cid] = pid
        contact_to_account[cid] = aid

    # 3. Backfill evidence from legacy activities (preserving URN, provenance, content hash)
    urn_to_evidence_id: dict[str, int] = {}
    activities = conn.execute("SELECT * FROM activities").fetchall()
    for a in activities:
        akeys = set(a.keys())
        urn = str(a["urn"])
        cid = a["contact_id"]
        pid = contact_to_person.get(int(cid)) if cid is not None else None
        acct_name = a["account_name"] if "account_name" in akeys else None
        aid = contact_to_account.get(int(cid)) if cid is not None else None
        if aid is None and acct_name:
            aid = _find_or_create_account_for_backfill(conn, str(acct_name), now=a["fetched_at"] or now)

        text_val = str(a["text"] or "")
        url_val = str(a["post_url"] or "")
        chash = compute_content_hash(text_val, url_val)
        provenance = {
            "legacy_activity_urn": urn,
            "activity_type": a["activity_type"],
            "source": a["source"] if "source" in akeys else "linkedin",
        }
        conn.execute(
            """
            INSERT OR IGNORE INTO evidence (
                external_urn, source, scope, activity_type, account_id, person_id,
                attributed_account_name, source_url, title, raw_text, parent_text,
                published_at, retrieved_at, content_hash, provenance_json,
                attribution_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                urn,
                (a["source"] if "source" in akeys and a["source"] else "linkedin"),
                (a["scope"] if "scope" in akeys and a["scope"] else "person"),
                a["activity_type"],
                aid,
                pid,
                str(acct_name) if acct_name else None,
                url_val,
                a["item_title"] if "item_title" in akeys else None,
                text_val,
                a["parent_post_text"],
                a["published_at"],
                a["fetched_at"] or now,
                chash,
                json.dumps(provenance),
                "verified" if aid is not None else "inferred",
                a["fetched_at"] or now,
            ),
        )
        ev_row = conn.execute(
            "SELECT id FROM evidence WHERE external_urn = ?", (urn,)
        ).fetchone()
        if ev_row:
            urn_to_evidence_id[urn] = int(ev_row["id"])

    # 4. Backfill assessments from legacy signals (preserving status, notes, dismiss_reason!)
    signals = conn.execute("SELECT * FROM signals ORDER BY id ASC").fetchall()
    for s in signals:
        skeys = set(s.keys())
        urn = str(s["activity_urn"])
        ev_id = urn_to_evidence_id.get(urn)
        ev_row = (
            conn.execute("SELECT account_id, person_id FROM evidence WHERE id = ?", (ev_id,)).fetchone()
            if ev_id
            else None
        )
        aid = ev_row["account_id"] if ev_row else None
        pid = ev_row["person_id"] if ev_row else None
        if aid is None and "inferred_company" in skeys and s["inferred_company"]:
            aid = _find_or_create_account_for_backfill(conn, str(s["inferred_company"]), now=s["created_at"] or now)

        conn.execute(
            """
            INSERT OR IGNORE INTO assessments (
                scan_id, account_id, person_id, legacy_signal_id, pitch_fingerprint,
                evidence_ids_json, scoring_method, scoring_version, is_relevant,
                confidence, signal_type, reasoning, evidence_quote, quote_verified,
                suggested_angle, linkedin_note, status, dismiss_reason, agent_notes,
                assessed_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'llm_classifier', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                s["scan_id"],
                aid,
                pid,
                s["id"],
                s["pitch_fingerprint"] if "pitch_fingerprint" in skeys else None,
                json.dumps([ev_id] if ev_id else []),
                (s["scoring_version"] if "scoring_version" in skeys and s["scoring_version"] else "v2"),
                s["is_relevant"],
                s["confidence"],
                s["signal_type"],
                s["reasoning"] or "",
                s["evidence_quote"],
                s["quote_verified"],
                s["suggested_angle"],
                s["linkedin_note"] or "",
                s["status"],
                s["dismiss_reason"] if "dismiss_reason" in skeys else None,
                s["agent_notes"],
                s["created_at"] or now,
            ),
        )


def _migration_002_phase3_priorities_and_profiles(conn: sqlite3.Connection) -> None:
    """Adds priority history snapshots and extended Product Profile fields (proof points & constraints)."""
    existing_cols = {
        str(r["name"]) for r in conn.execute("PRAGMA table_info(product_profiles)").fetchall()
    }
    if "approved_proof_points_json" not in existing_cols:
        conn.execute(
            "ALTER TABLE product_profiles ADD COLUMN approved_proof_points_json TEXT NOT NULL DEFAULT '[]'"
        )
    if "implementation_constraints_json" not in existing_cols:
        conn.execute(
            "ALTER TABLE product_profiles ADD COLUMN implementation_constraints_json TEXT NOT NULL DEFAULT '[]'"
        )

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS account_priority_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            product_profile_id INTEGER REFERENCES product_profiles(id) ON DELETE SET NULL,
            priority_score REAL NOT NULL,
            fit_score REAL NOT NULL,
            timing_score REAL NOT NULL,
            evidence_score REAL NOT NULL,
            access_score REAL NOT NULL,
            disqualifier_penalty REAL NOT NULL DEFAULT 0.0,
            recommended INTEGER NOT NULL DEFAULT 0,
            independent_evidence_count INTEGER NOT NULL DEFAULT 0,
            reasons_json TEXT NOT NULL DEFAULT '[]',
            snapshot_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_priority_snapshots_acct
            ON account_priority_snapshots(account_id, product_profile_id, snapshot_at DESC, id DESC);
        """
    )


def _migration_003_phase4_buying_committee(conn: sqlite3.Connection) -> None:
    """Adds Phase 4 buying-committee metadata on people/affiliations and stakeholder_research_runs."""
    people_cols = {
        str(r["name"]) for r in conn.execute("PRAGMA table_info(people)").fetchall()
    }
    if "contact_details_json" not in people_cols:
        conn.execute(
            "ALTER TABLE people ADD COLUMN contact_details_json TEXT NOT NULL DEFAULT '[]'"
        )

    aff_cols = {
        str(r["name"])
        for r in conn.execute("PRAGMA table_info(person_affiliations)").fetchall()
    }
    if "evidence_relationship" not in aff_cols:
        conn.execute(
            "ALTER TABLE person_affiliations ADD COLUMN evidence_relationship TEXT NOT NULL DEFAULT 'likely_owner'"
        )
    if "buying_role" not in aff_cols:
        conn.execute(
            "ALTER TABLE person_affiliations ADD COLUMN buying_role TEXT"
        )
    if "supporting_evidence_ids_json" not in aff_cols:
        conn.execute(
            "ALTER TABLE person_affiliations ADD COLUMN supporting_evidence_ids_json TEXT NOT NULL DEFAULT '[]'"
        )
    if "intro_route_notes" not in aff_cols:
        conn.execute(
            "ALTER TABLE person_affiliations ADD COLUMN intro_route_notes TEXT"
        )
    if "uncertainty_notes" not in aff_cols:
        conn.execute(
            "ALTER TABLE person_affiliations ADD COLUMN uncertainty_notes TEXT"
        )

    # Mark historical affiliations that authored evidence rows as `expressed_pain`
    conn.execute(
        """
        UPDATE person_affiliations
        SET evidence_relationship = 'expressed_pain'
        WHERE person_id IN (
            SELECT DISTINCT person_id FROM evidence WHERE person_id IS NOT NULL
        )
        """
    )

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS stakeholder_research_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            product_profile_id INTEGER REFERENCES product_profiles(id) ON DELETE SET NULL,
            mode TEXT NOT NULL CHECK (mode IN ('mock', 'live')),
            depth TEXT NOT NULL DEFAULT 'standard',
            adapters_used_json TEXT NOT NULL DEFAULT '[]',
            roles_requested_json TEXT NOT NULL DEFAULT '[]',
            stakeholders_found INTEGER NOT NULL DEFAULT 0,
            missing_roles_json TEXT NOT NULL DEFAULT '[]',
            provider_requests INTEGER NOT NULL DEFAULT 0,
            estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
            warnings_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_stakeholder_runs_account
            ON stakeholder_research_runs(account_id, created_at DESC, id DESC);
        """
    )


MIGRATIONS: list[tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (1, "phase2_persistent_book_of_business_and_evidence_assessments", _migration_001_phase2_book_of_business),
    (2, "phase3_explainable_priorities_and_profile_fields", _migration_002_phase3_priorities_and_profiles),
    (3, "phase4_buying_committee_and_stakeholder_runs", _migration_003_phase4_buying_committee),
]


def apply_migrations(conn: sqlite3.Connection) -> list[int]:
    """
    Applies any pending versioned migrations in order and records them in `schema_migrations`.
    Returns list of newly applied migration version numbers.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )
    applied_rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    applied = {int(r["version"]) for r in applied_rows}
    newly_applied: list[int] = []

    for version, name, fn in MIGRATIONS:
        if version in applied:
            continue
        fn(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (version, name, _utc_now()),
        )
        newly_applied.append(version)

    return newly_applied


def list_applied_migrations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT version, name, applied_at FROM schema_migrations ORDER BY version ASC"
    ).fetchall()
    return [
        {"version": int(r["version"]), "name": str(r["name"]), "applied_at": str(r["applied_at"])}
        for r in rows
    ]
