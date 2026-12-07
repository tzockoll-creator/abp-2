"""Phase 4 Buying Committee Discovery & Full 8-Step MVP Release Gate Tests."""

from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi.testclient import TestClient

from app import accounts as accounts_store
from app import config, db
from app.main import app
from app.migrations import compute_content_hash


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _seed_account_evidence(
    *,
    account_id: int,
    source: str,
    activity_type: str,
    title: str,
    raw_text: str,
    source_url: str,
    confidence: float,
    signal_type: str,
    days_ago: int = 5,
    person_id: int | None = None,
    scope: str = "account",
) -> int:
    now = db.utc_now_iso()
    pub = _iso_days_ago(days_ago)
    urn = f"urn:p4:{source}:{uuid.uuid4().hex[:12]}"
    with db.get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO evidence (
                external_urn, source, scope, activity_type, account_id, person_id,
                attributed_account_name, source_url, title, raw_text,
                published_at, retrieved_at, content_hash, provenance_json,
                attribution_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, '{}', 'verified', ?)
            """,
            (
                urn,
                source,
                scope,
                activity_type,
                account_id,
                person_id,
                source_url,
                title,
                raw_text,
                pub,
                now,
                compute_content_hash(raw_text, source_url),
                now,
            ),
        )
        ev_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO assessments (
                account_id, person_id, evidence_ids_json, scoring_method, scoring_version,
                is_relevant, confidence, signal_type, reasoning, evidence_quote,
                quote_verified, suggested_angle, linkedin_note, status, assessed_at
            ) VALUES (?, ?, ?, 'llm_classifier', 'v2', 1, ?, ?, ?, ?, 1, 'Reach out on initiative.', 'Hi!', 'new', ?)
            """,
            (
                account_id,
                person_id,
                json.dumps([ev_id]),
                confidence,
                signal_type,
                f"Backed by {source} trigger: {title}",
                raw_text[:180],
                now,
            ),
        )
        conn.execute(
            """
            INSERT INTO account_source_coverage (
                account_id, source, status, last_researched_at, last_signal_at,
                items_found, warnings_json, updated_at
            ) VALUES (?, ?, 'succeeded', ?, ?, 1, '[]', ?)
            ON CONFLICT(account_id, source) DO UPDATE SET
                status = 'succeeded',
                items_found = items_found + 1,
                last_researched_at = excluded.last_researched_at,
                last_signal_at = excluded.last_signal_at,
                updated_at = excluded.updated_at
            """,
            (account_id, source, now, pub, now),
        )
    return ev_id


def test_account_level_evidence_only_triggers_buying_committee_discovery(client: TestClient):
    """
    Phase 4 Acceptance 1:
    Strong account-level evidence (ATS Job + SEC 10-K, ZERO LinkedIn posts/talks/people)
    surfaces 2-3 supported `likely_owner` stakeholders with identity sources, verification
    status, and explicit missing-role gaps — without fabricating emails.
    """
    acct = accounts_store.create_account(
        {
            "canonical_name": "Meridian Freight Systems",
            "domain": "meridianfreight.example.com",
            "industry": "Logistics & Distribution",
            "geography": "Texas",
        }
    )
    aid = acct["id"]

    # Seed ONLY account-level evidence (zero person-scoped LinkedIn/talks)
    _seed_account_evidence(
        account_id=aid,
        source="jobs",
        activity_type="job_posting",
        title="Principal EDI & Freight Invoice Reconciliation Lead",
        raw_text=(
            "Meridian Freight Systems is hiring a Principal Lead to replace manual three-way "
            "freight invoice reconciliation and automate carrier exception alerts across 18 warehouses."
        ),
        source_url="https://boards.greenhouse.io/meridianfreight/jobs/4419",
        confidence=0.88,
        signal_type="Funded Hiring",
        days_ago=6,
    )
    _seed_account_evidence(
        account_id=aid,
        source="sec_edgar",
        activity_type="sec_filing",
        title="Form 10-K Supply Chain Modernization Mandate",
        raw_text=(
            "In our FY2026 Form 10-K, management identified freight audit automation and "
            "shipment exception visibility as core operational modernization priorities."
        ),
        source_url="https://www.sec.gov/Archives/edgar/data/000999999/meridian-10k.htm",
        confidence=0.86,
        signal_type="Executive Mandate",
        days_ago=12,
    )

    # Before discovery: recommended by account-level evidence alone, 0 stakeholders, 4 gaps
    brief_before = client.get(f"/api/accounts/{aid}/brief")
    assert brief_before.status_code == 200
    b0 = brief_before.json()
    assert b0["priority"]["recommended"] is True
    assert len(b0["buying_committee"]["stakeholders"]) == 0
    assert len(b0["buying_committee"]["missing_roles"]) == 4
    access_before = b0["priority"]["dimensions"]["access"]["score"]

    # Trigger bounded stakeholder discovery (mock mode = $0 spend)
    disc_resp = client.post(
        f"/api/accounts/{aid}/buying-committee/discover",
        json={"mock": True, "depth": "standard", "max_stakeholders": 4},
    )
    assert disc_resp.status_code == 200
    disc = disc_resp.json()
    assert disc["provider_requests"] == 0
    assert disc["estimated_cost_usd"] == 0.0

    bc = disc["buying_committee"]
    assert 2 <= len(bc["stakeholders"]) <= 3
    for st in bc["stakeholders"]:
        # Never falsely labeled as `expressed_pain` when nobody posted!
        assert st["evidence_relationship"] == "likely_owner"
        assert st["supporting_evidence_ids"] == []
        assert len(st["identity_sources"]) >= 1
        assert st["affiliation_verification_status"] in ("verified", "inferred")
        # Never fabricate or guess email patterns
        assert st["email"] is None

    # `technical_evaluator` explicitly reported as a missing role in standard depth
    missing_role_keys = {m["role"] for m in bc["missing_roles"]}
    assert "technical_evaluator" in missing_role_keys
    assert bc["last_research_run"] is not None
    assert bc["last_research_run"]["mode"] == "mock"

    # Brief & Access score reflect discovered buying committee immediately
    brief_after = client.get(f"/api/accounts/{aid}/brief").json()
    assert brief_after["priority"]["dimensions"]["access"]["score"] > access_before
    assert len(brief_after["buying_committee"]["stakeholders"]) == len(bc["stakeholders"])


def test_expressed_pain_vs_likely_owner_and_manual_warm_route_separation(client: TestClient):
    """
    Phase 4 Acceptance 2:
    Explicitly separates a person who expressed pain (`expressed_pain` with linked evidence IDs)
    from discovered role owners (`likely_owner`) and manually recorded warm routes (`relationship_route`).
    """
    acct = accounts_store.create_account(
        {"canonical_name": "Brazos Cold Chain", "domain": "brazoscold.example.com"}
    )
    aid = acct["id"]
    now = db.utc_now_iso()

    # Seed a person who actually authored a LinkedIn pain post
    with db.get_db() as conn:
        p_cur = conn.execute(
            """
            INSERT INTO people (
                person_uid, full_name, linkedin_url, identity_sources_json,
                created_at, updated_at
            ) VALUES (?, 'Maya Chen', 'https://www.linkedin.com/in/maya-chen-brazos', '["linkedin_post"]', ?, ?)
            """,
            (str(uuid.uuid4()), now, now),
        )
        maya_id = int(p_cur.lastrowid)
        conn.execute(
            """
            INSERT INTO person_affiliations (
                person_id, account_id, company_name, title, role_category,
                buying_role, evidence_relationship, is_current, verification_status, source, created_at
            ) VALUES (?, ?, 'Brazos Cold Chain', 'Director of Freight Ops', 'potential_champion',
                      'potential_champion', 'expressed_pain', 1, 'verified', 'linkedin', ?)
            """,
            (maya_id, aid, now),
        )

    ev_id = _seed_account_evidence(
        account_id=aid,
        source="linkedin",
        activity_type="post",
        title="Freight reconciliation pain post",
        raw_text="We are actively evaluating automated freight invoice reconciliation tools after losing 30 hours/week.",
        source_url="https://www.linkedin.com/posts/maya-chen-brazos_1234",
        confidence=0.92,
        signal_type="Active Evaluation",
        days_ago=3,
        person_id=maya_id,
        scope="person",
    )

    # Discover likely owners alongside the existing pain author
    disc = client.post(
        f"/api/accounts/{aid}/buying-committee/discover",
        json={"mock": True, "depth": "standard"},
    )
    assert disc.status_code == 200

    # Add a manual warm intro route for Technical Evaluator
    warm = client.post(
        f"/api/accounts/{aid}/stakeholders",
        json={
            "full_name": "Jordan Lee",
            "title": "Principal Enterprise Architect",
            "buying_role": "technical_evaluator",
            "evidence_relationship": "relationship_route",
            "intro_route_notes": "Former colleague of our VP Solutions; warm intro available.",
            "affiliation_verification_status": "verified",
            "identity_source": "manual_crm",
        },
    )
    assert warm.status_code == 201

    bc = client.get(f"/api/accounts/{aid}/buying-committee").json()
    by_name = {s["full_name"]: s for s in bc["stakeholders"]}

    assert "Maya Chen" in by_name
    assert by_name["Maya Chen"]["evidence_relationship"] == "expressed_pain"
    assert ev_id in by_name["Maya Chen"]["supporting_evidence_ids"]

    assert "Jordan Lee" in by_name
    assert by_name["Jordan Lee"]["evidence_relationship"] == "relationship_route"
    assert "warm intro" in (by_name["Jordan Lee"]["intro_route_notes"] or "").lower()

    likely_owners = [s for s in bc["stakeholders"] if s["evidence_relationship"] == "likely_owner"]
    assert len(likely_owners) >= 2
    assert all(s["supporting_evidence_ids"] == [] for s in likely_owners)
    # All 4 core roles now covered!
    assert bc["missing_roles"] == []


def test_insufficient_discovery_reports_missing_roles_without_fabricating(client: TestClient):
    """
    Phase 4 Acceptance 3:
    When public/contact sources yield no supported candidates, returns empty stakeholders
    and explicit `missing_roles` — NEVER fabricating names or guessed emails.
    """
    acct = accounts_store.create_account(
        {"canonical_name": "Stealth Obscure Logistics", "domain": "stealthobscure.example.com"}
    )
    aid = acct["id"]

    resp = client.post(
        f"/api/accounts/{aid}/buying-committee/discover",
        json={"mock": True, "depth": "standard"},
    )
    assert resp.status_code == 200
    data = resp.json()
    bc = data["buying_committee"]
    assert bc["stakeholders"] == []
    assert len(bc["missing_roles"]) == 4
    assert {m["role"] for m in bc["missing_roles"]} == {
        "functional_owner",
        "potential_champion",
        "economic_buyer",
        "technical_evaluator",
    }
    assert len(data["warnings"]) >= 1


def test_live_public_web_adapter_respects_budget_and_flags_affiliation_mismatch(client: TestClient, monkeypatch):
    """
    Phase 4 Acceptance 4:
    Live public-web adapter verifies current affiliation cleanly (marking matches `verified`
    and mismatches `unverified` with explicit uncertainty notes) and enforces `max_budget_usd`.
    """
    monkeypatch.setenv("SERPER_API_KEY", "test-serper-key")
    monkeypatch.setenv("APIFY_API_TOKEN", "test-apify-token")

    acct = accounts_store.create_account(
        {"canonical_name": "Lone Star Distribution", "domain": "lonestardist.example.com"}
    )
    aid = acct["id"]

    async def fake_serper_query(client, api_key, query, endpoint="search", num=8, max_age_days=None):
        if "CFO" in query or "Chief Financial" in query:
            return [
                {
                    "title": "Rachel Adams - Chief Financial Officer - Lone Star Distribution | LinkedIn",
                    "link": "https://www.linkedin.com/in/rachel-adams-lsd",
                    "snippet": "CFO at Lone Star Distribution in Dallas, Texas.",
                }
            ]
        return [
            {
                "title": "Victor Morales - VP of Supply Chain - Lone Star Distribution | LinkedIn",
                "link": "https://www.linkedin.com/in/victor-morales-lsd",
                "snippet": "VP of Supply Chain at Lone Star Distribution.",
            }
        ]

    async def fake_enrich_profiles(winner_contacts, *, mock=True, max_profiles=10, progress_cb=None):
        return (
            {
                "https://www.linkedin.com/in/rachel-adams-lsd": {
                    "title": "Chief Financial Officer",
                    "company": "Lone Star Distribution",
                    "location": "Dallas, Texas",
                },
                "https://www.linkedin.com/in/victor-morales-lsd": {
                    "title": "VP of Operations",
                    "company": "Completely Different Logistics Inc",
                    "location": "Denver, Colorado",
                },
            },
            1,
        )

    monkeypatch.setattr("app.sources.contacts_adapter.serper_query", fake_serper_query)
    monkeypatch.setattr("app.sources.contacts_adapter.enrich_winner_profiles", fake_enrich_profiles)

    try:
        resp = client.post(
            f"/api/accounts/{aid}/buying-committee/discover",
            json={
                "mock": False,
                "roles": ["economic_buyer", "functional_owner"],
                "verify_affiliation": True,
                "max_stakeholders": 4,
                "max_budget_usd": 0.05,
                "depth": "light",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["estimated_cost_usd"] <= 0.05
        assert data["provider_requests"] >= 2
        assert db.sum_live_spend_today_usd() >= data["estimated_cost_usd"]

        by_name = {s["full_name"]: s for s in data["buying_committee"]["stakeholders"]}
        assert by_name["Rachel Adams"]["affiliation_verification_status"] == "verified"
        assert by_name["Rachel Adams"]["verified_at"] is not None
        assert "apify_linkedin_profile_verified" in by_name["Rachel Adams"]["identity_sources"]
        assert by_name["Rachel Adams"]["email"] is None

        # Mismatched former employee is explicitly flagged unverified and leaves role in missing_roles
        assert by_name["Victor Morales"]["affiliation_verification_status"] == "unverified"
        assert "affiliation mismatch" in (by_name["Victor Morales"]["uncertainty_notes"] or "").lower()
        missing_keys = {m["role"] for m in data["buying_committee"]["missing_roles"]}
        assert "functional_owner" in missing_keys
        assert "economic_buyer" not in missing_keys

        # Tight budget cap stops cleanly after 1 query
        acct2 = accounts_store.create_account({"canonical_name": "Cap Test Corp"})
        cap_resp = client.post(
            f"/api/accounts/{acct2['id']}/buying-committee/discover",
            json={
                "mock": False,
                "roles": ["economic_buyer", "functional_owner", "potential_champion"],
                "verify_affiliation": False,
                "max_budget_usd": 0.002,
                "depth": "light",
            },
        )
        assert cap_resp.status_code == 200
        cap_data = cap_resp.json()
        assert cap_data["provider_requests"] == 1
        assert cap_data["estimated_cost_usd"] <= 0.002
        assert any("max_budget_usd" in w for w in cap_data["warnings"])
    finally:
        pass


def test_mvp_release_gate_end_to_end_8_steps(isolated_db):
    """
    Full MVP Release Gate Verification (Phases 1-4):
    1. Import a book of 50 accounts via CSV.
    2. Research selected accounts on demand.
    3. See complete and explicitly partial source coverage.
    4. Receive <= 10 defensible account priorities.
    5. Inspect a sourced Account Brief with traceable facts, labeled HYPOTHESIS, and unknown budget.
    6. Review researched stakeholders and explicit missing-role gaps.
    7. Export complete CSV without truncation.
    8. Simulate restart and verify all 50 accounts, evidence, assessments, and stakeholders persist.
    """
    # Step 1: Build and import a 50-account CSV book of business
    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf)
    writer.writerow(["Company Name", "Website", "CRM ID", "Industry", "Territory", "Owner"])
    for idx in range(1, 51):
        writer.writerow(
            [
                f"Enterprise Account {idx:02d}",
                f"acct{idx:02d}.example.com",
                f"CRM-{idx:04d}",
                "Logistics & Retail",
                "Texas",
                "Rep A",
            ]
        )

    with TestClient(app) as client:
        imp = client.post(
            "/api/accounts/import/commit",
            json={"csv_text": csv_buf.getvalue()},
        )
        assert imp.status_code == 200
        imp_data = imp.json()
        assert imp_data["created_count"] == 50
        assert imp_data["error_count"] == 0
        acct_ids = imp_data["created_ids"]
        assert len(acct_ids) == 50

        # Step 2: Research top selected accounts on demand (mock multi-source scan)
        scan_resp = client.post(
            "/api/scans?wait=true",
            json={
                "pitch_or_pain": "Automating three-way freight invoice reconciliation and carrier exception alerts",
                "account_ids": acct_ids[:3],
                "sources": ["linkedin", "jobs", "news_blogs"],
                "mock": True,
            },
        )
        assert scan_resp.status_code == 200
        assert scan_resp.json()["status"] == "completed"

        # Add strong multi-source evidence on Account 01 & explicit partial coverage failure on `sec_edgar`
        top_aid = acct_ids[0]
        _seed_account_evidence(
            account_id=top_aid,
            source="jobs",
            activity_type="job_posting",
            title="VP Freight Audit & Invoice Automation",
            raw_text=(
                "Enterprise Account 01 is hiring to replace manual three-way freight invoice "
                "reconciliation and eliminate carrier billing discrepancies."
            ),
            source_url="https://boards.greenhouse.io/acct01/jobs/101",
            confidence=0.90,
            signal_type="Funded Hiring",
            days_ago=4,
        )
        _seed_account_evidence(
            account_id=top_aid,
            source="news_blogs",
            activity_type="news",
            title="Enterprise Account 01 announces logistics ERP modernization",
            raw_text=(
                "Enterprise Account 01 announced a multi-warehouse logistics modernization "
                "program targeting automated freight settlement and shipment exception alerts."
            ),
            source_url="https://news.example.com/acct01-modernization",
            confidence=0.87,
            signal_type="Executive Mandate",
            days_ago=8,
        )
        now = db.utc_now_iso()
        with db.get_db() as conn:
            conn.execute(
                """
                INSERT INTO account_source_coverage (
                    account_id, source, status, last_researched_at, items_found,
                    last_error, warnings_json, updated_at
                ) VALUES (?, 'sec_edgar', 'failed', ?, 0, 'SEC timeout (simulated partial failure)', '["retry recommended"]', ?)
                ON CONFLICT(account_id, source) DO UPDATE SET
                    status = 'failed', last_error = excluded.last_error, updated_at = excluded.updated_at
                """,
                (top_aid, now, now),
            )

        # Step 3: Verify complete and explicitly partial source coverage on durable accounts
        acct_detail = client.get(f"/api/accounts/{top_aid}").json()
        assert acct_detail["coverage"]["jobs"]["status"] == "succeeded"
        assert acct_detail["coverage"]["sec_edgar"]["status"] == "failed"
        assert "timeout" in (acct_detail["coverage"]["sec_edgar"]["last_error"] or "").lower()

        # Step 4: Query priorities -> <= 10 defensible recommendations (fewer when 47+ accounts unresearched)
        prio_resp = client.get("/api/priorities?limit=10")
        assert prio_resp.status_code == 200
        prio = prio_resp.json()
        assert prio["total_accounts_evaluated"] >= 50
        assert 1 <= prio["recommended_count"] <= 10
        assert any(r["account_id"] == top_aid for r in prio["recommended"])
        assert "not calibrated purchase probabilities" in prio["score_disclaimer"].lower()

        # Step 5: Inspect sourced Account Brief (traceable facts, HYPOTHESIS, Budget: unknown)
        brief = client.get(f"/api/accounts/{top_aid}/brief").json()
        assert len(brief["supporting_evidence"]) >= 2
        assert all(h["label"] == "HYPOTHESIS" for h in brief["initiative_hypotheses"])
        assert any(u["topic"] == "Budget" and u["status"] == "unknown" for u in brief["unknowns"])
        assert "sec_edgar" in brief["priority"]["research_uncertainty"]["failed_sources"]

        # Step 6: Discover buying committee via bounded top-N endpoint & inspect gaps
        batch_bc = client.post(
            "/api/priorities/discover-top",
            json={"top_n": 3, "mock": True, "max_budget_usd": 0.25},
        )
        assert batch_bc.status_code == 200
        assert batch_bc.json()["accounts_processed"] >= 1

        bc = client.get(f"/api/accounts/{top_aid}/buying-committee").json()
        assert len(bc["stakeholders"]) >= 2
        assert len(bc["missing_roles"]) >= 1

        # Step 7: Export complete CSV without silent truncation
        exp = client.get("/api/signals/export.csv")
        assert exp.status_code == 200
        csv_rows = list(csv.DictReader(io.StringIO(exp.text)))
        all_sigs = client.get("/api/signals?limit=200").json()
        assert len(csv_rows) == len(all_sigs)
        assert len(csv_rows) > 0

    # Step 8: Simulate application restart & confirm durable persistence across all entities
    db.init_db()
    db.mark_interrupted_scans_on_startup()
    with TestClient(app) as restarted_client:
        accts_after = restarted_client.get("/api/accounts?limit=100").json()
        assert accts_after["total"] >= 50
        persisted_crm_ids = {a["crm_id"] for a in accts_after["items"] if a.get("crm_id")}
        assert len(persisted_crm_ids) == 50
        ev_after = restarted_client.get(f"/api/accounts/{top_aid}/evidence").json()
        assert len(ev_after) >= 2
        bc_after = restarted_client.get(f"/api/accounts/{top_aid}/buying-committee").json()
        assert len(bc_after["stakeholders"]) >= 2
