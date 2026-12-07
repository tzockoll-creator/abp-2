"""Phase 4: Buying Committee Discovery, Persistence & Coverage Service.

Core guarantees:
- Works from account-level evidence alone (jobs, SEC, news, GitHub) even when nobody
  at the target account has posted on LinkedIn or spoken at a conference.
- Explicitly separates `expressed_pain` (authored a pain signal) from `likely_owner`
  (inferred/discovered functional/economic/technical owner) and `relationship_route`
  (known warm contact / intro route).
- Persists every stakeholder durably in `people` + `person_affiliations`, and every
  discovery execution in `stakeholder_research_runs` with visible provider requests
  and estimated USD cost.
- Never fabricates people or guessed emails; surfaces explicit `missing_roles` gaps
  whenever required buying-committee roles lack supported candidates.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any, Optional

from app import accounts as accounts_store
from app import db
from app.config import get_settings
from app.db import get_db, utc_now_iso
from app.schemas import ManualStakeholderCreateRequest
from app.sources.contacts_adapter import (
    REQUIRED_BUYING_ROLES,
    ROLE_LABELS,
    ContactDetailCandidate,
    StakeholderCandidate,
    classify_buying_role,
    get_active_contact_adapters,
)
from app.sources.utils import canonicalize_linkedin_url

RELATIONSHIP_LABELS: dict[str, str] = {
    "expressed_pain": "Expressed Pain",
    "likely_owner": "Likely Owner",
    "relationship_route": "Warm Route",
    "unknown": "Unclassified",
}

_RELATIONSHIP_PRIORITY = {
    "expressed_pain": 0,
    "relationship_route": 1,
    "likely_owner": 2,
    "unknown": 3,
}

_VERIFICATION_PRIORITY = {
    "verified": 0,
    "sourced_unverified": 1,
    "inferred": 2,
    "unverified": 3,
}

_ROLE_ORDER = {
    "economic_buyer": 0,
    "functional_owner": 1,
    "potential_champion": 2,
    "technical_evaluator": 3,
    "other_stakeholder": 4,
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


def _merge_string_lists(existing: list[str], incoming: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in [*existing, *incoming]:
        clean = str(item or "").strip()
        if not clean:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            out.append(clean)
    return out


def _merge_contact_details(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for item in existing:
        if not isinstance(item, dict):
            continue
        k = (str(item.get("type") or "other").lower(), str(item.get("value") or "").strip().lower())
        if k[1]:
            by_key[k] = dict(item)
    for item in incoming:
        if not isinstance(item, dict):
            continue
        k = (str(item.get("type") or "other").lower(), str(item.get("value") or "").strip().lower())
        if not k[1]:
            continue
        prev = by_key.get(k)
        if not prev:
            by_key[k] = dict(item)
        else:
            prev_rank = _VERIFICATION_PRIORITY.get(str(prev.get("verification_status") or "unverified"), 3)
            new_rank = _VERIFICATION_PRIORITY.get(str(item.get("verification_status") or "unverified"), 3)
            if new_rank <= prev_rank:
                by_key[k] = dict(item)
    return list(by_key.values())


def _upsert_stakeholder_candidate(
    conn: sqlite3.Connection,
    account_id: int,
    cand: StakeholderCandidate,
    *,
    now: str,
) -> tuple[int, int]:
    """
    Idempotently persists a stakeholder candidate into `people` and `person_affiliations`.
    Never downgrades `expressed_pain` to `likely_owner`, and never overwrites verified
    fields with unverified ones unless an explicit live mismatch check flagged it.
    Returns (person_id, affiliation_id).
    """
    clean_name = cand.full_name.strip()
    canon_li = canonicalize_linkedin_url(cand.linkedin_url or "") if cand.linkedin_url else None
    clean_email = (cand.email or "").strip() or None

    person_row = None
    if canon_li:
        person_row = conn.execute(
            "SELECT * FROM people WHERE LOWER(linkedin_url) = LOWER(?) LIMIT 1",
            (canon_li,),
        ).fetchone()
    if person_row is None:
        person_row = conn.execute(
            """
            SELECT p.* FROM people p
            JOIN person_affiliations pa ON pa.person_id = p.id
            WHERE pa.account_id = ? AND LOWER(p.full_name) = LOWER(?)
            LIMIT 1
            """,
            (account_id, clean_name),
        ).fetchone()

    incoming_contacts = [cd.to_dict() for cd in cand.contact_details]
    if canon_li and not any(c.get("type") == "linkedin" for c in incoming_contacts):
        incoming_contacts.append(
            {
                "type": "linkedin",
                "value": canon_li,
                "source": cand.identity_sources[0] if cand.identity_sources else cand.source_adapter,
                "verification_status": (
                    "verified" if cand.affiliation_verification_status == "verified" else "sourced_unverified"
                ),
                "verified_at": cand.verified_at,
            }
        )
    if clean_email and not any(c.get("type") == "email" for c in incoming_contacts):
        incoming_contacts.append(
            {
                "type": "email",
                "value": clean_email,
                "source": cand.identity_sources[0] if cand.identity_sources else cand.source_adapter,
                "verification_status": cand.email_verification_status,
                "verified_at": cand.verified_at if cand.email_verification_status == "verified" else None,
            }
        )

    if person_row is None:
        cur = conn.execute(
            """
            INSERT INTO people (
                person_uid, full_name, linkedin_url, email, email_verification_status,
                location, identity_sources_json, contact_details_json,
                verified_at, uncertainty_notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                clean_name,
                canon_li,
                clean_email,
                cand.email_verification_status if clean_email else "unverified",
                cand.location,
                json.dumps(_merge_string_lists([], cand.identity_sources)),
                json.dumps(incoming_contacts),
                cand.verified_at,
                cand.uncertainty_notes,
                now,
                now,
            ),
        )
        person_id = int(cur.lastrowid)
    else:
        person_id = int(person_row["id"])
        existing_sources = _safe_json(person_row["identity_sources_json"], [])
        merged_sources = _merge_string_lists(existing_sources, cand.identity_sources)
        existing_contacts = _safe_json(person_row["contact_details_json"], [])
        merged_contacts = _merge_contact_details(existing_contacts, incoming_contacts)

        existing_email = person_row["email"]
        existing_email_status = str(person_row["email_verification_status"] or "unverified")
        next_email = existing_email
        next_email_status = existing_email_status
        if clean_email and (
            not existing_email
            or _VERIFICATION_PRIORITY.get(cand.email_verification_status, 3)
            <= _VERIFICATION_PRIORITY.get(existing_email_status, 3)
        ):
            next_email = clean_email
            next_email_status = cand.email_verification_status

        conn.execute(
            """
            UPDATE people
            SET linkedin_url = COALESCE(linkedin_url, ?),
                email = ?,
                email_verification_status = ?,
                location = COALESCE(?, location),
                identity_sources_json = ?,
                contact_details_json = ?,
                verified_at = COALESCE(?, verified_at),
                uncertainty_notes = COALESCE(?, uncertainty_notes),
                updated_at = ?
            WHERE id = ?
            """,
            (
                canon_li,
                next_email,
                next_email_status,
                cand.location,
                json.dumps(merged_sources),
                json.dumps(merged_contacts),
                cand.verified_at,
                cand.uncertainty_notes,
                now,
                person_id,
            ),
        )

    # Upsert person_affiliation for (person_id, account_id)
    existing_aff = conn.execute(
        """
        SELECT * FROM person_affiliations
        WHERE person_id = ? AND account_id = ? AND is_current = 1
        ORDER BY id DESC LIMIT 1
        """,
        (person_id, account_id),
    ).fetchone()

    role_val = cand.buying_role or classify_buying_role(cand.title)
    is_explicit_mismatch = bool(
        cand.uncertainty_notes and cand.uncertainty_notes.lower().startswith("affiliation mismatch:")
    )

    if existing_aff is None:
        cur = conn.execute(
            """
            INSERT INTO person_affiliations (
                person_id, account_id, company_name, title, role_category, is_current,
                verification_status, source, verified_at,
                evidence_relationship, buying_role, supporting_evidence_ids_json,
                intro_route_notes, uncertainty_notes, created_at
            ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, '[]', ?, ?, ?)
            """,
            (
                person_id,
                account_id,
                cand.company_name,
                cand.title,
                role_val,
                cand.affiliation_verification_status,
                cand.source_adapter,
                cand.verified_at,
                cand.evidence_relationship,
                role_val,
                cand.intro_route_notes,
                cand.uncertainty_notes,
                now,
            ),
        )
        affiliation_id = int(cur.lastrowid)
    else:
        affiliation_id = int(existing_aff["id"])
        prev_rel = str(existing_aff["evidence_relationship"] or "likely_owner")
        # Never downgrade `expressed_pain` to `likely_owner`
        if prev_rel == "expressed_pain":
            next_rel = "expressed_pain"
        elif cand.evidence_relationship == "relationship_route" or prev_rel == "relationship_route":
            next_rel = "relationship_route"
        else:
            next_rel = cand.evidence_relationship

        prev_verif = str(existing_aff["verification_status"] or "inferred")
        if is_explicit_mismatch:
            next_verif = "unverified"
        elif _VERIFICATION_PRIORITY.get(cand.affiliation_verification_status, 3) <= _VERIFICATION_PRIORITY.get(prev_verif, 3):
            next_verif = cand.affiliation_verification_status
        else:
            next_verif = prev_verif

        next_uncertainty = (
            cand.uncertainty_notes
            if is_explicit_mismatch
            else (None if next_verif == "verified" else (cand.uncertainty_notes or existing_aff["uncertainty_notes"]))
        )

        conn.execute(
            """
            UPDATE person_affiliations
            SET title = COALESCE(?, title),
                buying_role = COALESCE(?, buying_role),
                role_category = COALESCE(?, role_category),
                verification_status = ?,
                verified_at = COALESCE(?, verified_at),
                evidence_relationship = ?,
                intro_route_notes = COALESCE(?, intro_route_notes),
                uncertainty_notes = ?
            WHERE id = ?
            """,
            (
                cand.title or None,
                role_val,
                role_val,
                next_verif,
                cand.verified_at,
                next_rel,
                cand.intro_route_notes,
                next_uncertainty,
                affiliation_id,
            ),
        )

    return person_id, affiliation_id


def get_buying_committee(
    account_id: int,
    *,
    required_roles: Optional[list[str]] = None,
) -> Optional[dict[str, Any]]:
    """
    Returns the full durable Buying Committee view for `account_id`, including:
    - Structured stakeholders separating `expressed_pain` vs `likely_owner` vs `relationship_route`
    - Explicit `missing_roles` research gaps
    - Latest `stakeholder_research_runs` record
    """
    acct = accounts_store.get_account(account_id)
    if not acct:
        return None

    target_roles = list(required_roles) if required_roles else list(REQUIRED_BUYING_ROLES)

    with get_db() as conn:
        aff_rows = conn.execute(
            """
            SELECT
                p.id AS person_id,
                p.person_uid,
                p.full_name,
                p.linkedin_url,
                p.email,
                p.email_verification_status,
                p.location,
                p.identity_sources_json,
                p.contact_details_json,
                p.verified_at AS person_verified_at,
                p.uncertainty_notes AS person_uncertainty_notes,
                pa.id AS affiliation_id,
                pa.company_name,
                pa.title,
                pa.role_category,
                pa.buying_role,
                pa.evidence_relationship,
                pa.supporting_evidence_ids_json,
                pa.verification_status,
                pa.source,
                pa.verified_at AS aff_verified_at,
                pa.intro_route_notes,
                pa.uncertainty_notes AS aff_uncertainty_notes
            FROM person_affiliations pa
            JOIN people p ON p.id = pa.person_id
            WHERE pa.account_id = ? AND pa.is_current = 1
            ORDER BY pa.id DESC
            """,
            (account_id,),
        ).fetchall()

        # Collect evidence IDs authored by each person at this account
        ev_rows = conn.execute(
            """
            SELECT id, person_id FROM evidence
            WHERE account_id = ? AND person_id IS NOT NULL
            ORDER BY id ASC
            """,
            (account_id,),
        ).fetchall()
        authored_evidence_by_person: dict[int, list[int]] = {}
        for er in ev_rows:
            pid = int(er["person_id"])
            authored_evidence_by_person.setdefault(pid, []).append(int(er["id"]))

        run_row = conn.execute(
            """
            SELECT * FROM stakeholder_research_runs
            WHERE account_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (account_id,),
        ).fetchone()

    # Deduplicate by person_id (keep highest-priority affiliation if duplicates exist)
    by_person: dict[int, dict[str, Any]] = {}
    for r in aff_rows:
        pid = int(r["person_id"])
        authored_ids = authored_evidence_by_person.get(pid, [])
        stored_ev_ids = _safe_json(r["supporting_evidence_ids_json"], [])
        merged_ev_ids = sorted({int(x) for x in [*authored_ids, *stored_ev_ids] if str(x).isdigit()})

        rel = str(r["evidence_relationship"] or "likely_owner")
        if authored_ids:
            rel = "expressed_pain"

        title = str(r["title"] or "").strip()
        buying_role = str(r["buying_role"] or r["role_category"] or "").strip()
        if buying_role not in ROLE_LABELS:
            buying_role = classify_buying_role(title)

        verif_status = str(r["verification_status"] or "inferred")
        verified_at = r["aff_verified_at"] or r["person_verified_at"]
        identity_sources = _safe_json(r["identity_sources_json"], [])
        contact_details = _safe_json(r["contact_details_json"], [])

        # Ensure LinkedIn URL is represented in contact_details for consistent UI rendering
        if r["linkedin_url"] and not any(
            isinstance(cd, dict) and cd.get("type") == "linkedin" for cd in contact_details
        ):
            contact_details.append(
                {
                    "type": "linkedin",
                    "value": str(r["linkedin_url"]),
                    "source": str(r["source"] or "linkedin"),
                    "verification_status": "verified" if verif_status == "verified" else "sourced_unverified",
                    "verified_at": verified_at,
                }
            )

        record = {
            "person_id": pid,
            "person_uid": str(r["person_uid"]),
            "affiliation_id": int(r["affiliation_id"]),
            "full_name": str(r["full_name"]),
            "title": title or "Unknown Title",
            "company_name": str(r["company_name"] or acct["canonical_name"]),
            "buying_role": buying_role,
            "buying_role_label": ROLE_LABELS.get(buying_role, "Other Stakeholder"),
            "evidence_relationship": rel,
            "evidence_relationship_label": RELATIONSHIP_LABELS.get(rel, "Likely Owner"),
            "supporting_evidence_ids": merged_ev_ids,
            "linkedin_url": r["linkedin_url"],
            "email": r["email"],
            "email_verification_status": str(r["email_verification_status"] or "unverified"),
            "location": r["location"],
            "identity_sources": identity_sources,
            "contact_details": contact_details,
            "affiliation_verification_status": verif_status,
            "verified_at": verified_at,
            "source": str(r["source"] or "linkedin"),
            "intro_route_notes": r["intro_route_notes"],
            "uncertainty_notes": r["aff_uncertainty_notes"] or r["person_uncertainty_notes"],
        }
        prev = by_person.get(pid)
        if prev is None or (
            _RELATIONSHIP_PRIORITY.get(rel, 3),
            _VERIFICATION_PRIORITY.get(verif_status, 3),
        ) < (
            _RELATIONSHIP_PRIORITY.get(prev["evidence_relationship"], 3),
            _VERIFICATION_PRIORITY.get(prev["affiliation_verification_status"], 3),
        ):
            by_person[pid] = record

    stakeholders = sorted(
        by_person.values(),
        key=lambda s: (
            _RELATIONSHIP_PRIORITY.get(s["evidence_relationship"], 3),
            _VERIFICATION_PRIORITY.get(s["affiliation_verification_status"], 3),
            _ROLE_ORDER.get(s["buying_role"], 4),
            s["full_name"].lower(),
        ),
    )

    # Determine role coverage & explicit missing-role research gaps
    supported_by_role: dict[str, list[dict[str, Any]]] = {}
    unverified_by_role: dict[str, list[dict[str, Any]]] = {}
    for s in stakeholders:
        role_k = s["buying_role"]
        if s["affiliation_verification_status"] == "unverified":
            unverified_by_role.setdefault(role_k, []).append(s)
        else:
            supported_by_role.setdefault(role_k, []).append(s)

    missing_roles: list[dict[str, Any]] = []
    for role in target_roles:
        if role not in ROLE_LABELS:
            continue
        if supported_by_role.get(role):
            continue
        if unverified_by_role.get(role):
            missing_roles.append(
                {
                    "role": role,
                    "label": ROLE_LABELS[role],
                    "reason": "Only unverified or affiliation-mismatched candidate(s) found; verify current employment or identify an alternate stakeholder.",
                }
            )
        else:
            missing_roles.append(
                {
                    "role": role,
                    "label": ROLE_LABELS[role],
                    "reason": "No supported stakeholder identified in researched sources yet; deeper research or warm intro recommended.",
                }
            )

    last_research_run: Optional[dict[str, Any]] = None
    if run_row:
        last_research_run = {
            "id": int(run_row["id"]),
            "account_id": int(run_row["account_id"]),
            "product_profile_id": run_row["product_profile_id"],
            "mode": str(run_row["mode"]),
            "depth": str(run_row["depth"]),
            "adapters_used": _safe_json(run_row["adapters_used_json"], []),
            "roles_requested": _safe_json(run_row["roles_requested_json"], []),
            "stakeholders_found": int(run_row["stakeholders_found"]),
            "missing_roles": _safe_json(run_row["missing_roles_json"], []),
            "provider_requests": int(run_row["provider_requests"]),
            "estimated_cost_usd": float(run_row["estimated_cost_usd"]),
            "warnings": _safe_json(run_row["warnings_json"], []),
            "created_at": str(run_row["created_at"]),
        }

    covered_roles = sorted(r for r in target_roles if supported_by_role.get(r))
    expressed_count = sum(1 for s in stakeholders if s["evidence_relationship"] == "expressed_pain")
    likely_count = sum(1 for s in stakeholders if s["evidence_relationship"] == "likely_owner")
    warm_count = sum(1 for s in stakeholders if s["evidence_relationship"] == "relationship_route")
    verified_count = sum(1 for s in stakeholders if s["affiliation_verification_status"] == "verified")

    if not stakeholders:
        coverage_summary = f"No stakeholders identified yet ({len(missing_roles)} buying-committee role gap(s))."
    elif missing_roles:
        coverage_summary = (
            f"{len(stakeholders)} stakeholder(s) identified covering {len(covered_roles)}/{len(target_roles)} "
            f"core roles ({len(missing_roles)} gap(s) remaining)."
        )
    else:
        coverage_summary = (
            f"Full core buying-committee coverage: {len(stakeholders)} stakeholder(s) across all {len(target_roles)} roles."
        )

    return {
        "account_id": account_id,
        "account_name": acct["canonical_name"],
        "stakeholders": stakeholders,
        "missing_roles": missing_roles,
        "covered_roles": covered_roles,
        "expressed_pain_count": expressed_count,
        "likely_owner_count": likely_count,
        "relationship_route_count": warm_count,
        "verified_affiliation_count": verified_count,
        "coverage_summary": coverage_summary,
        "last_research_run": last_research_run,
    }


def add_manual_stakeholder(
    account_id: int,
    req: ManualStakeholderCreateRequest,
) -> Optional[dict[str, Any]]:
    """Records a known stakeholder or warm introduction route for a durable account."""
    acct = accounts_store.get_account(account_id)
    if not acct:
        return None

    now = utc_now_iso()
    role = req.buying_role or classify_buying_role(req.title)
    canon_li = canonicalize_linkedin_url(req.linkedin_url) if req.linkedin_url else None
    clean_email = (req.email or "").strip() or None

    contact_details: list[ContactDetailCandidate] = []
    if canon_li:
        contact_details.append(
            ContactDetailCandidate(
                type="linkedin",
                value=canon_li,
                source=req.identity_source,
                verification_status=(
                    "verified" if req.affiliation_verification_status == "verified" else "sourced_unverified"
                ),
                verified_at=now if req.affiliation_verification_status == "verified" else None,
            )
        )
    if clean_email:
        contact_details.append(
            ContactDetailCandidate(
                type="email",
                value=clean_email,
                source=req.identity_source,
                verification_status=req.email_verification_status,
                verified_at=now if req.email_verification_status == "verified" else None,
            )
        )

    cand = StakeholderCandidate(
        full_name=req.full_name.strip(),
        title=req.title.strip(),
        buying_role=role,
        company_name=acct["canonical_name"],
        linkedin_url=canon_li,
        email=clean_email,
        email_verification_status=req.email_verification_status if clean_email else "unverified",
        location=(req.location or "").strip() or None,
        identity_sources=[req.identity_source],
        contact_details=contact_details,
        affiliation_verification_status=req.affiliation_verification_status,
        verified_at=now if req.affiliation_verification_status == "verified" else None,
        uncertainty_notes=(req.uncertainty_notes or "").strip() or None,
        evidence_relationship=req.evidence_relationship,
        source_adapter=req.identity_source,
        intro_route_notes=(req.intro_route_notes or "").strip() or None,
    )

    with get_db() as conn:
        person_id, _ = _upsert_stakeholder_candidate(conn, account_id, cand, now=now)
        if req.evidence_relationship == "relationship_route" or req.intro_route_notes:
            conn.execute(
                """
                INSERT INTO relationships_outcomes (account_id, person_id, outcome_type, notes, recorded_at)
                VALUES (?, ?, 'intro_route_recorded', ?, ?)
                """,
                (account_id, person_id, req.intro_route_notes or f"Recorded {req.full_name} via {req.identity_source}", now),
            )

    committee = get_buying_committee(account_id)
    assert committee is not None
    return {
        "person_id": person_id,
        "buying_committee": committee,
    }


async def discover_buying_committee(
    account_id: int,
    *,
    product_profile_id: Optional[int] = None,
    roles: Optional[list[str]] = None,
    mock: bool = True,
    verify_affiliation: bool = False,
    max_stakeholders: int = 4,
    max_budget_usd: float = 0.25,
    depth: str = "standard",
) -> Optional[dict[str, Any]]:
    """
    Runs bounded buying-committee stakeholder discovery for `account_id`, persisting
    all supported candidates and recording a `stakeholder_research_runs` audit entry.
    """
    acct = accounts_store.get_account(account_id)
    if not acct:
        return None

    profile = accounts_store.get_product_profile(product_profile_id) if product_profile_id else None
    requested_roles = list(roles) if roles else list(REQUIRED_BUYING_ROLES)

    if not mock:
        settings = get_settings()
        daily_spend = db.sum_live_spend_today_usd()
        if daily_spend >= settings.max_daily_spend_usd:
            raise ValueError(
                f"DAILY_SPEND_LIMIT_EXCEEDED: Daily estimated spend (${daily_spend:.2f}) has reached "
                f"MAX_DAILY_ESTIMATED_SPEND_USD (${settings.max_daily_spend_usd:.2f})."
            )
        remaining_daily = max(0.0, settings.max_daily_spend_usd - daily_spend)
        max_budget_usd = min(max_budget_usd, remaining_daily)

    adapters = get_active_contact_adapters(mock=mock)
    adapters_used: list[str] = []
    all_candidates: list[StakeholderCandidate] = []
    warnings: list[str] = []
    total_requests = 0
    total_cost = 0.0
    remaining_budget = max_budget_usd

    for adapter in adapters:
        if len(all_candidates) >= max_stakeholders:
            break
        adapters_used.append(adapter.name)
        res = await adapter.discover_stakeholders(
            acct,
            requested_roles,
            product_profile=profile,
            max_stakeholders=max(1, max_stakeholders - len(all_candidates)),
            max_budget_usd=remaining_budget,
            verify_affiliation=verify_affiliation,
            depth=depth,
        )
        all_candidates.extend(res.candidates)
        total_requests += res.provider_requests
        total_cost = round(total_cost + res.estimated_cost_usd, 4)
        remaining_budget = max(0.0, round(max_budget_usd - total_cost, 4))
        warnings.extend(res.warnings)

    now = utc_now_iso()
    persisted_person_ids: list[int] = []
    with get_db() as conn:
        for cand in all_candidates[:max_stakeholders]:
            pid, _ = _upsert_stakeholder_candidate(conn, account_id, cand, now=now)
            persisted_person_ids.append(pid)

    # Re-read full buying committee so missing_roles reflects both existing + newly discovered people
    committee = get_buying_committee(account_id, required_roles=requested_roles)
    assert committee is not None
    missing_role_keys = [m["role"] for m in committee["missing_roles"]]

    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO stakeholder_research_runs (
                account_id, product_profile_id, mode, depth, adapters_used_json,
                roles_requested_json, stakeholders_found, missing_roles_json,
                provider_requests, estimated_cost_usd, warnings_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                product_profile_id,
                "mock" if mock else "live",
                depth,
                json.dumps(adapters_used),
                json.dumps(requested_roles),
                len(persisted_person_ids),
                json.dumps(missing_role_keys),
                total_requests,
                total_cost,
                json.dumps(warnings),
                now,
            ),
        )
        run_id = int(cur.lastrowid)

    # Refresh so `last_research_run` includes the run just persisted
    committee = get_buying_committee(account_id, required_roles=requested_roles)
    assert committee is not None
    return {
        "run_id": run_id,
        "mode": "mock" if mock else "live",
        "newly_persisted_count": len(persisted_person_ids),
        "provider_requests": total_requests,
        "estimated_cost_usd": total_cost,
        "warnings": warnings,
        "buying_committee": committee,
    }
