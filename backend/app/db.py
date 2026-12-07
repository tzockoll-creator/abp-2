"""SQLite database layer (WAL mode) and CRUD query helpers for signal-watch."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

from app.config import get_settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_name TEXT NOT NULL,
    account_domain TEXT,
    target_accounts_json TEXT NOT NULL DEFAULT '[]',
    territory_or_focus TEXT,
    enabled_sources_json TEXT NOT NULL DEFAULT '["linkedin"]',
    pitch_or_pain TEXT NOT NULL,
    search_queries_json TEXT NOT NULL DEFAULT '[]',
    target_titles_json TEXT NOT NULL DEFAULT '[]',
    pain_indicators_json TEXT NOT NULL DEFAULT '[]',
    enrich_winners INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL CHECK (mode IN ('mock', 'live')),
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed')),
    current_step TEXT NOT NULL DEFAULT 'queued',
    step_detail TEXT,
    stats_json TEXT NOT NULL DEFAULT '{}',
    error_message TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT,
    location TEXT,
    persona_fit TEXT,
    linkedin_url TEXT NOT NULL,
    snippet TEXT,
    enriched INTEGER NOT NULL DEFAULT 0,
    last_checked_at TEXT
);

CREATE TABLE IF NOT EXISTS activities (
    urn TEXT PRIMARY KEY,
    contact_id INTEGER REFERENCES contacts(id) ON DELETE CASCADE,
    source TEXT NOT NULL DEFAULT 'linkedin',
    scope TEXT NOT NULL DEFAULT 'person',
    account_name TEXT,
    item_title TEXT,
    activity_type TEXT NOT NULL,
    text TEXT NOT NULL,
    parent_post_text TEXT,
    post_url TEXT NOT NULL,
    published_at TEXT,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    activity_urn TEXT NOT NULL REFERENCES activities(urn) ON DELETE CASCADE,
    source TEXT NOT NULL DEFAULT 'linkedin',
    scope TEXT NOT NULL DEFAULT 'person',
    is_relevant INTEGER NOT NULL,
    confidence REAL NOT NULL,
    signal_type TEXT NOT NULL,
    reasoning TEXT NOT NULL DEFAULT '',
    evidence_quote TEXT NOT NULL,
    quote_verified INTEGER NOT NULL DEFAULT 1,
    suggested_angle TEXT NOT NULL,
    linkedin_note TEXT NOT NULL DEFAULT '',
    author_role_fit TEXT NOT NULL DEFAULT 'Unknown',
    inferred_company TEXT,
    persona_rationale TEXT NOT NULL DEFAULT '',
    agent_notes TEXT,
    dismiss_reason TEXT,
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'queued', 'reviewed', 'actioned', 'dismissed')),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scans_created_at ON scans(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_contacts_scan_id ON contacts(scan_id);
CREATE INDEX IF NOT EXISTS idx_contacts_linkedin_url ON contacts(linkedin_url);
CREATE INDEX IF NOT EXISTS idx_signals_scan_id ON signals(scan_id);
CREATE INDEX IF NOT EXISTS idx_signals_status_conf ON signals(status, confidence DESC);
"""

MIGRATION_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "scans": [
        ("target_accounts_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("territory_or_focus", "TEXT"),
        ("enabled_sources_json", "TEXT NOT NULL DEFAULT '[\"linkedin\"]'"),
        ("search_queries_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("enrich_winners", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "contacts": [
        ("company", "TEXT"),
        ("location", "TEXT"),
        ("persona_fit", "TEXT"),
        ("enriched", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "activities": [
        ("source", "TEXT NOT NULL DEFAULT 'linkedin'"),
        ("scope", "TEXT NOT NULL DEFAULT 'person'"),
        ("account_name", "TEXT"),
        ("item_title", "TEXT"),
    ],
    "signals": [
        ("source", "TEXT NOT NULL DEFAULT 'linkedin'"),
        ("scope", "TEXT NOT NULL DEFAULT 'person'"),
        ("author_role_fit", "TEXT NOT NULL DEFAULT 'Unknown'"),
        ("inferred_company", "TEXT"),
        ("persona_rationale", "TEXT NOT NULL DEFAULT ''"),
        ("dismiss_reason", "TEXT"),
    ],
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    db_path = get_settings().db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """Idempotently adds new columns to existing SQLite databases."""
    for table, specs in MIGRATION_COLUMNS.items():
        existing = {
            str(r["name"])
            for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for col_name, col_def in specs:
            if col_name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


def _migrate_activities_table_if_needed(conn: sqlite3.Connection) -> None:
    """
    Rebuilds `activities` if it still has legacy `contact_id NOT NULL` or
    `CHECK (activity_type IN ('post', 'comment'))`, so multi-source account-scoped
    triggers (`contact_id IS NULL`, `activity_type='job_posting'`, etc.) persist cleanly
    with zero loss of historical rows.
    """
    info = {str(r["name"]): dict(r) for r in conn.execute("PRAGMA table_info(activities)").fetchall()}
    sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='activities'"
    ).fetchone()
    create_sql = str(sql_row["sql"] or "") if sql_row else ""

    needs_rebuild = (
        (info.get("contact_id", {}).get("notnull") == 1)
        or ("IN ('post', 'comment')" in create_sql)
    )
    if not needs_rebuild:
        return

    conn.execute("PRAGMA foreign_keys=OFF;")
    try:
        conn.execute(
            """
            CREATE TABLE activities_new (
                urn TEXT PRIMARY KEY,
                contact_id INTEGER REFERENCES contacts(id) ON DELETE CASCADE,
                source TEXT NOT NULL DEFAULT 'linkedin',
                scope TEXT NOT NULL DEFAULT 'person',
                account_name TEXT,
                item_title TEXT,
                activity_type TEXT NOT NULL,
                text TEXT NOT NULL,
                parent_post_text TEXT,
                post_url TEXT NOT NULL,
                published_at TEXT,
                fetched_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO activities_new (
                urn, contact_id, source, scope, account_name, item_title,
                activity_type, text, parent_post_text, post_url, published_at, fetched_at
            )
            SELECT
                urn, contact_id,
                COALESCE(source, 'linkedin'),
                COALESCE(scope, 'person'),
                account_name, item_title,
                activity_type, text, parent_post_text, post_url, published_at, fetched_at
            FROM activities
            """
        )
        conn.execute("DROP TABLE activities")
        conn.execute("ALTER TABLE activities_new RENAME TO activities")
    finally:
        conn.execute("PRAGMA foreign_keys=ON;")


def init_db() -> None:
    with get_db() as conn:
        conn.executescript(SCHEMA_SQL)
        _ensure_columns(conn)
        _migrate_activities_table_if_needed(conn)


def _safe_json_loads(raw: Optional[str], fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return fallback


def _row_to_scan_dict(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    return {
        "id": row["id"],
        "account_name": row["account_name"],
        "account_domain": row["account_domain"],
        "target_accounts": (
            _safe_json_loads(row["target_accounts_json"], [])
            if "target_accounts_json" in keys
            else []
        ),
        "territory_or_focus": row["territory_or_focus"] if "territory_or_focus" in keys else None,
        "enabled_sources": (
            _safe_json_loads(row["enabled_sources_json"], ["linkedin"])
            if "enabled_sources_json" in keys
            else ["linkedin"]
        ),
        "pitch_or_pain": row["pitch_or_pain"],
        "search_queries": (
            _safe_json_loads(row["search_queries_json"], [])
            if "search_queries_json" in keys
            else []
        ),
        "target_titles": _safe_json_loads(row["target_titles_json"], []),
        "pain_indicators": _safe_json_loads(row["pain_indicators_json"], []),
        "enrich_winners": bool(row["enrich_winners"]) if "enrich_winners" in keys else False,
        "mode": row["mode"],
        "status": row["status"],
        "current_step": row["current_step"],
        "step_detail": row["step_detail"],
        "stats": _safe_json_loads(row["stats_json"], {}),
        "error_message": row["error_message"],
        "created_at": row["created_at"],
        "reused_existing": False,
    }


def create_scan(
    *,
    account_name: str,
    account_domain: Optional[str],
    pitch_or_pain: str,
    mode: str,
    target_accounts: Optional[list[str]] = None,
    territory_or_focus: Optional[str] = None,
    enabled_sources: Optional[list[str]] = None,
    enrich_winners: bool = False,
) -> int:
    now = utc_now_iso()
    sources = enabled_sources or ["linkedin"]
    initial_stats = {
        "search_queries_run": 0,
        "posts_scraped": 0,
        "comments_scraped": 0,
        "activities_scraped": 0,
        "duplicates_dropped": 0,
        "stale_dropped": 0,
        "noise_dropped": 0,
        "vendors_dropped": 0,
        "off_target_dropped": 0,
        "persona_dropped": 0,
        "activities_passed_filter": 0,
        "signals_scored": 0,
        "high_intent_signals": 0,
        "profiles_discovered": 0,
        "winners_enriched": 0,
        "apify_actor_runs": 0,
        "serper_requests": 0,
        "sec_requests": 0,
        "github_requests": 0,
        "gemini_requests": 0,
        "source_counts": {},
        "source_errors": {},
    }
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO scans (
                account_name, account_domain, target_accounts_json, territory_or_focus,
                enabled_sources_json, pitch_or_pain, search_queries_json,
                target_titles_json, pain_indicators_json,
                enrich_winners, mode, status, current_step, step_detail, stats_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, '[]', '[]', '[]', ?, ?, 'queued', 'queued', 'Waiting to start', ?, ?)
            """,
            (
                account_name,
                account_domain,
                json.dumps(target_accounts or []),
                territory_or_focus,
                json.dumps(sources),
                pitch_or_pain,
                1 if enrich_winners else 0,
                mode,
                json.dumps(initial_stats),
                now,
            ),
        )
        return int(cur.lastrowid)


def find_recent_matching_scan(
    *,
    account_name: str,
    pitch_or_pain: str,
    mode: str,
    within_hours: int,
    target_accounts: Optional[list[str]] = None,
    territory_or_focus: Optional[str] = None,
    enabled_sources: Optional[list[str]] = None,
) -> Optional[dict[str, Any]]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=within_hours)).isoformat()
    normalized_targets = sorted(a.strip().lower() for a in (target_accounts or []) if a and a.strip())
    norm_territory = (territory_or_focus or "").strip().lower()
    norm_sources = sorted(enabled_sources or ["linkedin"])
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM scans
            WHERE LOWER(account_name) = LOWER(?)
              AND TRIM(pitch_or_pain) = TRIM(?)
              AND mode = ?
              AND status IN ('queued', 'running', 'completed')
              AND created_at >= ?
            ORDER BY id DESC
            LIMIT 10
            """,
            (account_name.strip(), pitch_or_pain.strip(), mode, cutoff),
        ).fetchall()

    for row in rows:
        row_targets = sorted(
            str(a).strip().lower()
            for a in _safe_json_loads(row["target_accounts_json"], [])
            if str(a).strip()
        )
        row_territory = (row["territory_or_focus"] or "").strip().lower()
        row_sources = sorted(
            str(s) for s in _safe_json_loads(row["enabled_sources_json"], ["linkedin"])
        )
        if (
            row_targets == normalized_targets
            and row_territory == norm_territory
            and row_sources == norm_sources
        ):
            detail = get_scan(int(row["id"]))
            if detail:
                detail["reused_existing"] = True
            return detail
    return None


def count_live_scans_today() -> int:
    start_of_day = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    ).isoformat()
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM scans
            WHERE mode = 'live' AND created_at >= ?
            """,
            (start_of_day,),
        ).fetchone()
        return int(row["cnt"]) if row else 0


def update_scan_progress(
    scan_id: int,
    *,
    status: Optional[str] = None,
    current_step: Optional[str] = None,
    step_detail: Optional[str] = None,
    search_queries: Optional[list[str]] = None,
    target_titles: Optional[list[str]] = None,
    pain_indicators: Optional[list[str]] = None,
    target_accounts: Optional[list[str]] = None,
    stats: Optional[dict[str, Any]] = None,
    error_message: Optional[str] = None,
) -> None:
    assignments: list[str] = []
    params: list[Any] = []

    if status is not None:
        assignments.append("status = ?")
        params.append(status)
    if current_step is not None:
        assignments.append("current_step = ?")
        params.append(current_step)
    if step_detail is not None:
        assignments.append("step_detail = ?")
        params.append(step_detail)
    if search_queries is not None:
        assignments.append("search_queries_json = ?")
        params.append(json.dumps(search_queries))
    if target_titles is not None:
        assignments.append("target_titles_json = ?")
        params.append(json.dumps(target_titles))
    if pain_indicators is not None:
        assignments.append("pain_indicators_json = ?")
        params.append(json.dumps(pain_indicators))
    if target_accounts is not None:
        assignments.append("target_accounts_json = ?")
        params.append(json.dumps(target_accounts))
    if stats is not None:
        assignments.append("stats_json = ?")
        params.append(json.dumps(stats))
    if error_message is not None:
        assignments.append("error_message = ?")
        params.append(error_message)

    if not assignments:
        return

    params.append(scan_id)
    with get_db() as conn:
        conn.execute(
            f"UPDATE scans SET {', '.join(assignments)} WHERE id = ?",
            params,
        )


def list_scans(limit: int = 25) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM scans ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_row_to_scan_dict(r) for r in rows]


def get_scan(scan_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        scan_row = conn.execute(
            "SELECT * FROM scans WHERE id = ?",
            (scan_id,),
        ).fetchone()
        if not scan_row:
            return None

        contact_rows = conn.execute(
            "SELECT * FROM contacts WHERE scan_id = ? ORDER BY id ASC",
            (scan_id,),
        ).fetchall()

    scan = _row_to_scan_dict(scan_row)
    scan["contacts"] = [
        {
            "id": c["id"],
            "scan_id": c["scan_id"],
            "name": c["name"],
            "title": c["title"],
            "company": c["company"],
            "location": c["location"],
            "persona_fit": c["persona_fit"],
            "linkedin_url": c["linkedin_url"],
            "snippet": c["snippet"],
            "enriched": bool(c["enriched"]),
            "last_checked_at": c["last_checked_at"],
        }
        for c in contact_rows
    ]
    scan["top_signals"] = list_signals(scan_id=scan_id, relevant_only=True, limit=10)
    return scan


def insert_contacts(scan_id: int, contacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    inserted: list[dict[str, Any]] = []
    with get_db() as conn:
        for item in contacts:
            prior_checked = None
            if item.get("linkedin_url"):
                prior_row = conn.execute(
                    """
                    SELECT MAX(last_checked_at) AS last_checked_at
                    FROM contacts
                    WHERE LOWER(linkedin_url) = LOWER(?) AND last_checked_at IS NOT NULL
                    """,
                    (item["linkedin_url"],),
                ).fetchone()
                prior_checked = prior_row["last_checked_at"] if prior_row else None

            cur = conn.execute(
                """
                INSERT INTO contacts (
                    scan_id, name, title, company, location, persona_fit,
                    linkedin_url, snippet, enriched, last_checked_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    scan_id,
                    item["name"],
                    item["title"],
                    item.get("company"),
                    item.get("location"),
                    item.get("persona_fit"),
                    item.get("linkedin_url") or "",
                    item.get("snippet"),
                    1 if item.get("enriched") else 0,
                    prior_checked,
                ),
            )
            inserted.append(
                {
                    "id": int(cur.lastrowid),
                    "scan_id": scan_id,
                    "name": item["name"],
                    "title": item["title"],
                    "company": item.get("company"),
                    "location": item.get("location"),
                    "persona_fit": item.get("persona_fit"),
                    "linkedin_url": item.get("linkedin_url") or "",
                    "snippet": item.get("snippet"),
                    "enriched": bool(item.get("enriched")),
                    "last_checked_at": prior_checked,
                }
            )
    return inserted


def update_contact_enrichment(
    scan_id: int,
    linkedin_url: str,
    *,
    title: Optional[str] = None,
    company: Optional[str] = None,
    location: Optional[str] = None,
    snippet: Optional[str] = None,
    enriched: bool = True,
) -> None:
    assignments: list[str] = []
    params: list[Any] = []
    if title:
        assignments.append("title = ?")
        params.append(title)
    if company:
        assignments.append("company = ?")
        params.append(company)
    if location:
        assignments.append("location = ?")
        params.append(location)
    if snippet:
        assignments.append("snippet = ?")
        params.append(snippet)
    if enriched:
        assignments.append("enriched = 1")
    if not assignments:
        return
    params.extend([scan_id, linkedin_url])
    with get_db() as conn:
        conn.execute(
            f"""
            UPDATE contacts
            SET {', '.join(assignments)}
            WHERE scan_id = ? AND LOWER(linkedin_url) = LOWER(?)
            """,
            params,
        )


def mark_contacts_checked(linkedin_urls: list[str], checked_at: Optional[str] = None) -> None:
    if not linkedin_urls:
        return
    stamp = checked_at or utc_now_iso()
    placeholders = ",".join("?" for _ in linkedin_urls)
    lowered = [u.lower() for u in linkedin_urls]
    with get_db() as conn:
        conn.execute(
            f"UPDATE contacts SET last_checked_at = ? WHERE LOWER(linkedin_url) IN ({placeholders})",
            [stamp, *lowered],
        )


def get_existing_activity_urns(candidate_urns: Optional[list[str]] = None) -> set[str]:
    with get_db() as conn:
        if candidate_urns is not None:
            if not candidate_urns:
                return set()
            placeholders = ",".join("?" for _ in candidate_urns)
            rows = conn.execute(
                f"SELECT urn FROM activities WHERE urn IN ({placeholders})",
                candidate_urns,
            ).fetchall()
        else:
            rows = conn.execute("SELECT urn FROM activities").fetchall()
    return {str(r["urn"]) for r in rows}


def upsert_activities(activities: list[dict[str, Any]], *, update_contact_on_conflict: bool = False) -> None:
    if not activities:
        return
    now = utc_now_iso()
    with get_db() as conn:
        for act in activities:
            if update_contact_on_conflict:
                conn.execute(
                    """
                    INSERT INTO activities (
                        urn, contact_id, source, scope, account_name, item_title,
                        activity_type, text, parent_post_text, post_url, published_at, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(urn) DO UPDATE SET
                        contact_id = excluded.contact_id,
                        source = excluded.source,
                        scope = excluded.scope,
                        account_name = excluded.account_name,
                        item_title = excluded.item_title,
                        activity_type = excluded.activity_type,
                        text = excluded.text,
                        parent_post_text = excluded.parent_post_text,
                        post_url = excluded.post_url,
                        published_at = excluded.published_at,
                        fetched_at = excluded.fetched_at
                    """,
                    (
                        act["urn"],
                        act.get("contact_id"),
                        act.get("source") or "linkedin",
                        act.get("scope") or "person",
                        act.get("account_name"),
                        act.get("item_title"),
                        act["activity_type"],
                        act["text"],
                        act.get("parent_post_text"),
                        act["post_url"],
                        act.get("published_at"),
                        act.get("fetched_at") or now,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO activities (
                        urn, contact_id, source, scope, account_name, item_title,
                        activity_type, text, parent_post_text, post_url, published_at, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        act["urn"],
                        act.get("contact_id"),
                        act.get("source") or "linkedin",
                        act.get("scope") or "person",
                        act.get("account_name"),
                        act.get("item_title"),
                        act["activity_type"],
                        act["text"],
                        act.get("parent_post_text"),
                        act["post_url"],
                        act.get("published_at"),
                        act.get("fetched_at") or now,
                    ),
                )


def insert_signals(scan_id: int, evaluations: list[dict[str, Any]]) -> None:
    if not evaluations:
        return
    now = utc_now_iso()
    with get_db() as conn:
        for ev in evaluations:
            conn.execute(
                """
                INSERT INTO signals (
                    scan_id, activity_urn, source, scope, is_relevant, confidence, signal_type,
                    reasoning, evidence_quote, quote_verified, suggested_angle,
                    linkedin_note, author_role_fit, inferred_company, persona_rationale,
                    agent_notes, dismiss_reason, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    scan_id,
                    ev["activity_urn"],
                    ev.get("source") or "linkedin",
                    ev.get("scope") or "person",
                    1 if ev["is_relevant"] else 0,
                    float(ev["confidence"]),
                    ev["signal_type"],
                    ev.get("reasoning", ""),
                    ev["evidence_quote"],
                    1 if ev.get("quote_verified", True) else 0,
                    ev["suggested_angle"],
                    ev.get("linkedin_note", ""),
                    ev.get("author_role_fit", "Unknown"),
                    ev.get("inferred_company") or None,
                    ev.get("persona_rationale", ""),
                    ev.get("agent_notes"),
                    ev.get("dismiss_reason"),
                    ev.get("status", "new"),
                    now,
                ),
            )


SIGNAL_SELECT_SQL = """
SELECT
    sig.id,
    sig.scan_id,
    sc.account_name,
    sc.account_domain,
    COALESCE(sig.source, a.source, 'linkedin') AS source,
    COALESCE(sig.scope, a.scope, 'person') AS scope,
    a.account_name AS activity_account_name,
    a.item_title,
    c.id AS contact_id,
    c.name AS contact_name,
    c.title AS contact_title,
    c.company AS contact_company,
    c.location AS contact_location,
    c.linkedin_url AS contact_linkedin_url,
    sig.author_role_fit,
    sig.inferred_company,
    sig.persona_rationale,
    sig.activity_urn,
    a.activity_type,
    a.text AS activity_text,
    a.parent_post_text,
    a.post_url,
    a.published_at,
    sig.is_relevant,
    sig.confidence,
    sig.signal_type,
    sig.reasoning,
    sig.evidence_quote,
    sig.quote_verified,
    sig.suggested_angle,
    sig.linkedin_note,
    sig.agent_notes,
    sig.dismiss_reason,
    sig.status,
    sig.created_at
FROM signals sig
JOIN scans sc ON sc.id = sig.scan_id
JOIN activities a ON a.urn = sig.activity_urn
LEFT JOIN contacts c ON c.id = a.contact_id
"""


def _hydrate_signal_row(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    scope = data.get("scope") or "person"
    if scope == "person" and data.get("contact_id") is None:
        data["contact_id"] = 0
        data["contact_name"] = ""
        data["contact_title"] = ""
        data["contact_linkedin_url"] = ""
    elif scope == "account":
        data["contact_id"] = data.get("contact_id") or 0
        data["contact_name"] = data.get("contact_name") or ""
        data["contact_title"] = data.get("contact_title") or ""
        data["contact_linkedin_url"] = data.get("contact_linkedin_url") or ""

    resolved_company = (
        (data.get("contact_company") or "").strip()
        or (data.get("activity_account_name") or "").strip()
        or (data.get("inferred_company") or "").strip()
        or None
    )

    return {
        "id": data["id"],
        "scan_id": data["scan_id"],
        "account_name": data["account_name"],
        "account_domain": data["account_domain"],
        "source": data.get("source") or "linkedin",
        "scope": scope,
        "item_title": data.get("item_title") or None,
        "contact_id": int(data.get("contact_id") or 0),
        "contact_name": data.get("contact_name") or "",
        "contact_title": data.get("contact_title") or "",
        "contact_company": resolved_company,
        "contact_location": (data.get("contact_location") or "").strip() or None,
        "contact_linkedin_url": data.get("contact_linkedin_url") or "",
        "author_role_fit": data.get("author_role_fit") or "Unknown",
        "persona_rationale": data.get("persona_rationale") or "",
        "activity_urn": data["activity_urn"],
        "activity_type": data["activity_type"],
        "activity_text": data["activity_text"],
        "parent_post_text": data["parent_post_text"],
        "post_url": data["post_url"],
        "published_at": data["published_at"],
        "is_relevant": bool(data["is_relevant"]),
        "confidence": round(float(data["confidence"]), 4),
        "signal_type": data["signal_type"],
        "reasoning": data["reasoning"] or "",
        "evidence_quote": data["evidence_quote"],
        "quote_verified": bool(data["quote_verified"]),
        "suggested_angle": data["suggested_angle"],
        "linkedin_note": data["linkedin_note"] or "",
        "agent_notes": data["agent_notes"],
        "dismiss_reason": data.get("dismiss_reason") or None,
        "status": data["status"],
        "created_at": data["created_at"],
    }


def list_signals(
    *,
    scan_id: Optional[int] = None,
    account_name: Optional[str] = None,
    account_domain: Optional[str] = None,
    source: Optional[str] = None,
    scope: Optional[str] = None,
    min_confidence: float = 0.0,
    status: Optional[str] = None,
    relevant_only: bool = False,
    limit: int = 200,
) -> list[dict[str, Any]]:
    clauses: list[str] = ["sig.confidence >= ?"]
    params: list[Any] = [min_confidence]

    if scan_id is not None:
        clauses.append("sig.scan_id = ?")
        params.append(scan_id)
    if account_name:
        clauses.append(
            "(LOWER(sc.account_name) LIKE LOWER(?) "
            "OR LOWER(COALESCE(c.company, a.account_name, sig.inferred_company, '')) LIKE LOWER(?))"
        )
        like_term = f"%{account_name.strip()}%"
        params.extend([like_term, like_term])
    if account_domain:
        clauses.append("LOWER(sc.account_domain) = LOWER(?)")
        params.append(account_domain.strip())
    if source:
        clauses.append("COALESCE(sig.source, a.source, 'linkedin') = ?")
        params.append(source)
    if scope:
        clauses.append("COALESCE(sig.scope, a.scope, 'person') = ?")
        params.append(scope)
    if status:
        clauses.append("sig.status = ?")
        params.append(status)
    if relevant_only:
        clauses.append("sig.is_relevant = 1")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)

    with get_db() as conn:
        rows = conn.execute(
            f"""
            {SIGNAL_SELECT_SQL}
            {where_sql}
            ORDER BY sig.confidence DESC, sig.id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [_hydrate_signal_row(conn, r) for r in rows]


def get_signal(signal_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            f"{SIGNAL_SELECT_SQL} WHERE sig.id = ?",
            (signal_id,),
        ).fetchone()
        if not row:
            return None
        return _hydrate_signal_row(conn, row)


def update_signal(
    signal_id: int,
    *,
    status: Optional[str] = None,
    agent_notes: Optional[str] = None,
    update_notes: bool = False,
    dismiss_reason: Optional[str] = None,
    update_dismiss_reason: bool = False,
) -> Optional[dict[str, Any]]:
    assignments: list[str] = []
    params: list[Any] = []
    if status is not None:
        assignments.append("status = ?")
        params.append(status)
        if status != "dismissed" and not update_dismiss_reason:
            assignments.append("dismiss_reason = NULL")
    if update_notes:
        assignments.append("agent_notes = ?")
        params.append(agent_notes)
    if update_dismiss_reason:
        assignments.append("dismiss_reason = ?")
        params.append(dismiss_reason)

    if assignments:
        params.append(signal_id)
        with get_db() as conn:
            cur = conn.execute(
                f"UPDATE signals SET {', '.join(assignments)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
    return get_signal(signal_id)
