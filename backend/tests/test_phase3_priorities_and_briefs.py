"""Phase 3 Acceptance Tests: Explainable 5-Dimension Account Priorities & Sourced Account Briefs."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app import db
from app.migrations import compute_content_hash
from app.priorities import timing_decay_factor


def _add_evidence_and_assessment(
    *,
    account_id: int,
    source: str,
    activity_type: str,
    title: str,
    raw_text: str,
    source_url: str,
    days_ago: int = 5,
    signal_type: str = "Tech Modernization",
    confidence: float = 0.85,
    is_relevant: bool = True,
    reasoning: str = "Relevant modernization trigger",
    status: str = "new",
    dismiss_reason: str | None = None,
) -> int:
    now = datetime.now(timezone.utc)
    pub_iso = (now - timedelta(days=days_ago)).isoformat()
    ret_iso = now.isoformat()
    urn = f"ev:{source}:{uuid.uuid4().hex[:12]}"
    chash = compute_content_hash(raw_text, source_url)

    with db.get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO evidence (
                external_urn, source, scope, activity_type, account_id,
                source_url, title, raw_text, published_at, retrieved_at,
                content_hash, provenance_json, attribution_status, created_at
            ) VALUES (?, ?, 'account', ?, ?, ?, ?, ?, ?, ?, ?, '{}', 'verified', ?)
            """,
            (urn, source, activity_type, account_id, source_url, title, raw_text, pub_iso, ret_iso, chash, ret_iso),
        )
        ev_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO assessments (
                account_id, evidence_ids_json, scoring_method, scoring_version,
                is_relevant, confidence, signal_type, reasoning, evidence_quote,
                quote_verified, suggested_angle, status, dismiss_reason, assessed_at
            ) VALUES (?, ?, 'llm_classifier', 'v2', ?, ?, ?, ?, ?, 1, 'Opener', ?, ?, ?)
            """,
            (
                account_id,
                json.dumps([ev_id]),
                1 if is_relevant else 0,
                confidence,
                signal_type,
                reasoning,
                raw_text[:140],
                status,
                dismiss_reason,
                ret_iso,
            ),
        )
        conn.execute(
            """
            INSERT INTO account_source_coverage (
                account_id, source, status, last_researched_at, items_found, updated_at
            ) VALUES (?, ?, 'succeeded', ?, 1, ?)
            ON CONFLICT(account_id, source) DO UPDATE SET
                status = 'succeeded',
                last_researched_at = excluded.last_researched_at,
                items_found = account_source_coverage.items_found + 1,
                updated_at = excluded.updated_at
            """,
            (account_id, source, ret_iso, ret_iso),
        )
    return ev_id


def test_corroborated_initiative_outranks_isolated_generic_post(client: TestClient) -> None:
    """Acceptance: A relevant initiative supported by independent evidence outranks an isolated generic post."""
    generic_acct = client.post(
        "/api/accounts",
        json={"canonical_name": "Generic Post Corp", "domain": "genericpost.example.com"},
    ).json()
    corroborated_acct = client.post(
        "/api/accounts",
        json={
            "canonical_name": "Corroborated Freight Inc",
            "domain": "corroboratedfreight.example.com",
            "industry": "Logistics",
            "known_technologies": ["SAP ERP"],
        },
    ).json()

    # Isolated generic post
    _add_evidence_and_assessment(
        account_id=generic_acct["id"],
        source="linkedin",
        activity_type="post",
        title="Thoughts on digital transformation",
        raw_text="Excited to share that digital transformation is important for modern companies.",
        source_url="https://linkedin.com/posts/generic-1",
        days_ago=3,
        signal_type="Tech Modernization",
        confidence=0.80,
    )

    # Corroborated initiative across 3 independent sources (ATS Job + SEC Filing + Talk)
    _add_evidence_and_assessment(
        account_id=corroborated_acct["id"],
        source="jobs",
        activity_type="job_posting",
        title="Lead Engineer — Freight Invoice Reconciliation Platform",
        raw_text=(
            "Corroborated Freight is hiring a Lead Engineer to replace manual spreadsheet "
            "three-way freight invoice matching across our regional distribution network."
        ),
        source_url="https://boards.greenhouse.io/corroborated/1",
        days_ago=6,
        signal_type="Funded Hiring",
        confidence=0.86,
    )
    _add_evidence_and_assessment(
        account_id=corroborated_acct["id"],
        source="sec_edgar",
        activity_type="sec_filing",
        title="Form 10-K — Supply Chain ERP Modernization",
        raw_text=(
            "Management highlighted supply chain automation and legacy ERP invoice reconciliation "
            "as a top operational priority for fiscal year 2026 across 14 distribution centers."
        ),
        source_url="https://www.sec.gov/Archives/edgar/data/12345/10k.htm",
        days_ago=12,
        signal_type="Executive Mandate",
        confidence=0.88,
    )
    _add_evidence_and_assessment(
        account_id=corroborated_acct["id"],
        source="talks",
        activity_type="talk",
        title="VP Supply Chain Keynote — Eliminating Freight Exceptions",
        raw_text=(
            "At the Logistics Summit, our VP of Supply Chain detailed how manual shipment exception "
            "triage creates carrier billing disputes and why we are automating reconciliation."
        ),
        source_url="https://youtube.com/watch?v=corrob1",
        days_ago=10,
        signal_type="Acute Workflow Pain",
        confidence=0.85,
    )

    resp = client.get("/api/priorities")
    assert resp.status_code == 200
    body = resp.json()
    assert "not calibrated purchase probabilities" in body["score_disclaimer"].lower()

    rec = body["recommended"]
    assert len(rec) >= 1
    assert rec[0]["account_id"] == corroborated_acct["id"]

    by_id = {x["account_id"]: x for x in [*body["recommended"], *body["insufficient_evidence"]]}
    corrob_score = by_id[corroborated_acct["id"]]
    generic_score = by_id[generic_acct["id"]]
    assert corrob_score["priority_score"] > generic_score["priority_score"]
    assert corrob_score["dimensions"]["evidence"]["score"] > generic_score["dimensions"]["evidence"]["score"]
    assert corrob_score["independent_evidence_count"] == 3
    assert set(corrob_score["distinct_sources"]) == {"jobs", "sec_edgar", "talks"}


def test_syndicated_copies_of_one_announcement_do_not_inflate_priority(client: TestClient) -> None:
    """Acceptance: Repeated copies of one announcement do not inflate priority."""
    single_acct = client.post(
        "/api/accounts",
        json={"canonical_name": "Single Press Corp", "domain": "singlepress.example.com"},
    ).json()
    syndicated_acct = client.post(
        "/api/accounts",
        json={"canonical_name": "Syndicated Press Corp", "domain": "syndicatedpress.example.com"},
    ).json()

    base_headline = "Regional Logistics Leader Announces Multi-Year Warehouse Automation and Cloud ERP Rollout"
    base_body = (
        "The company announced a multi-year warehouse automation and cloud ERP rollout across its "
        "southern distribution network to eliminate manual inventory and freight invoice bottlenecks."
    )

    # Single original announcement
    _add_evidence_and_assessment(
        account_id=single_acct["id"],
        source="news_blogs",
        activity_type="news",
        title=base_headline,
        raw_text=f"{base_headline} (PR Newswire) — {base_body}",
        source_url="https://prnewswire.example.com/release-1",
        days_ago=7,
        signal_type="Tech Modernization",
        confidence=0.84,
    )

    # 4 syndicated reprints of the exact same wire announcement across different publishers/URLs
    wire_outlets = [
        ("PR Newswire", "https://prnewswire.example.com/synd-1"),
        ("Yahoo Finance", "https://finance.yahoo.example.com/synd-2"),
        ("Reuters", "https://reuters.example.com/synd-3"),
        ("MSN Money", "https://msn.example.com/synd-4"),
    ]
    for outlet, url in wire_outlets:
        _add_evidence_and_assessment(
            account_id=syndicated_acct["id"],
            source="news_blogs",
            activity_type="news",
            title=base_headline,
            raw_text=f"{base_headline} ({outlet}) — {base_body}",
            source_url=url,
            days_ago=7,
            signal_type="Tech Modernization",
            confidence=0.84,
        )

    body = client.get("/api/priorities").json()
    all_eval = {x["account_id"]: x for x in [*body["recommended"], *body["insufficient_evidence"]]}

    s_item = all_eval[single_acct["id"]]
    syn_item = all_eval[syndicated_acct["id"]]

    assert syn_item["syndicated_duplicates_collapsed"] == 3
    assert syn_item["independent_evidence_count"] == 1
    assert syn_item["dimensions"]["evidence"]["score"] == s_item["dimensions"]["evidence"]["score"]
    assert syn_item["priority_score"] == s_item["priority_score"]


def test_account_brief_traceability_labeled_hypotheses_and_unknown_budget(client: TestClient) -> None:
    """Acceptance: Unknown budget remains unknown; every factual claim cites evidence; hypotheses are labeled."""
    acct = client.post(
        "/api/accounts",
        json={
            "canonical_name": "Brazos Supply Co",
            "domain": "brazossupply.example.com",
            "industry": "Industrial Distribution",
            "geography": "Houston, TX",
            "known_technologies": ["Oracle NetSuite"],
        },
    ).json()

    ev1 = _add_evidence_and_assessment(
        account_id=acct["id"],
        source="jobs",
        activity_type="job_posting",
        title="Director of Supply Chain Systems",
        raw_text=(
            "Brazos Supply Co is hiring a Director of Supply Chain Systems to modernize manual "
            "carrier portal tracking and automate freight invoice reconciliation in NetSuite."
        ),
        source_url="https://jobs.lever.co/brazos/1",
        days_ago=4,
        signal_type="Funded Hiring",
        confidence=0.88,
    )
    ev2 = _add_evidence_and_assessment(
        account_id=acct["id"],
        source="news_blogs",
        activity_type="news",
        title="Brazos Supply Appoints New Chief Information Officer",
        raw_text=(
            "Brazos Supply Co appointed a new CIO focused on ERP integration and logistics "
            "visibility across 18 regional warehouses."
        ),
        source_url="https://news.example.com/brazos-cio",
        days_ago=9,
        signal_type="Executive Mandate",
        confidence=0.86,
    )

    brief_resp = client.get(f"/api/accounts/{acct['id']}/brief")
    assert brief_resp.status_code == 200
    brief = brief_resp.json()

    # 1. Unknown budget MUST remain explicitly unknown
    unknown_topics = {u["topic"]: u for u in brief["unknowns"]}
    assert "Budget" in unknown_topics
    assert unknown_topics["Budget"]["status"] == "unknown"
    assert "unknown" in unknown_topics["Budget"]["detail"].lower()

    # 2. Every hypothesis MUST be visibly labeled HYPOTHESIS and cite stored evidence IDs
    assert len(brief["initiative_hypotheses"]) >= 1
    valid_ev_ids = {ev1, ev2}
    for hyp in brief["initiative_hypotheses"]:
        assert hyp["label"] == "HYPOTHESIS"
        assert set(hyp["supporting_evidence_ids"]).issubset(valid_ev_ids)
        assert len(hyp["supporting_evidence_ids"]) >= 1

    # 3. Every evidence-derived factual statement and supporting evidence item is traceable
    for fact in brief["company_overview_and_fit"]:
        if fact["source_type"] == "evidence_derived":
            assert len(fact["evidence_ids"]) >= 1
            assert set(fact["evidence_ids"]).issubset(valid_ev_ids)

    assert {ev["evidence_id"] for ev in brief["supporting_evidence"]} == valid_ev_ids
    for ev in brief["supporting_evidence"]:
        assert ev["source_url"].startswith("https://")
        assert ev["published_at"] is not None


def test_fewer_recommendations_when_insufficient_timing_decay_snapshots_and_disqualifiers(
    client: TestClient,
) -> None:
    # Verify recency decay curve ages older signals monotonically
    now = datetime.now(timezone.utc)
    d_fresh, _ = timing_decay_factor((now - timedelta(days=5)).isoformat(), now=now)
    d_mid, _ = timing_decay_factor((now - timedelta(days=60)).isoformat(), now=now)
    d_old, _ = timing_decay_factor((now - timedelta(days=200)).isoformat(), now=now)
    assert d_fresh > d_mid > d_old

    # Seed 1 qualified account + 2 unresearched accounts + 1 disqualified account
    good = client.post(
        "/api/accounts",
        json={"canonical_name": "Strong Signal Co", "domain": "strongsignal.example.com"},
    ).json()
    unresearched_1 = client.post(
        "/api/accounts",
        json={"canonical_name": "Unresearched One", "domain": "unres1.example.com"},
    ).json()
    unresearched_2 = client.post(
        "/api/accounts",
        json={"canonical_name": "Unresearched Two", "domain": "unres2.example.com"},
    ).json()
    disqualified = client.post(
        "/api/accounts",
        json={
            "canonical_name": "Boutique Agency Co",
            "domain": "boutiqueagency.example.com",
            "business_context": "We are a staffing consulting agency helping freight clients.",
        },
    ).json()

    _add_evidence_and_assessment(
        account_id=good["id"],
        source="linkedin",
        activity_type="post",
        title="Active vendor shortlist",
        raw_text=(
            "We are actively evaluating automated freight invoice reconciliation tools on a "
            "shortlist right now because spreadsheets are breaking at month-end close."
        ),
        source_url="https://linkedin.com/posts/strong-1",
        days_ago=3,
        signal_type="Active Evaluation",
        confidence=0.92,
    )
    _add_evidence_and_assessment(
        account_id=disqualified["id"],
        source="linkedin",
        activity_type="post",
        title="Agency note",
        raw_text="As a consulting agency we see freight teams struggling with reconciliation.",
        source_url="https://linkedin.com/posts/agency-1",
        days_ago=4,
        signal_type="Tech Modernization",
        confidence=0.78,
    )

    profile = client.post(
        "/api/product-profiles",
        json={
            "name": "Direct Shipper Profile",
            "pitch_or_pain": "Freight invoice reconciliation automation",
            "target_problems": ["freight invoice reconciliation", "spreadsheets"],
            "approved_proof_points": ["Cut reconciliation hours by 70% in 30 days"],
            "implementation_constraints": ["Requires ERP API or SFTP export"],
            "disqualifiers": ["consulting agency", "staffing"],
        },
    ).json()

    # Patch profile works cleanly
    patch_prof = client.patch(
        f"/api/product-profiles/{profile['id']}",
        json={"differentiators": ["Zero-code NetSuite & SAP connector"]},
    )
    assert patch_prof.status_code == 200
    assert patch_prof.json()["differentiators"] == ["Zero-code NetSuite & SAP connector"]

    # First priorities pass with save_snapshots=true
    p1 = client.get(
        "/api/priorities",
        params={"product_profile_id": profile["id"], "limit": 10, "save_snapshots": True},
    ).json()

    # Only 1 account meets the threshold (returns fewer than limit=10!)
    assert p1["recommended_count"] == 1
    assert p1["recommended"][0]["account_id"] == good["id"]
    insuff_ids = {x["account_id"] for x in p1["insufficient_evidence"]}
    assert {unresearched_1["id"], unresearched_2["id"], disqualified["id"]} <= insuff_ids

    # Disqualified account carries explicit disqualifier penalty
    dq_eval = next(x for x in p1["insufficient_evidence"] if x["account_id"] == disqualified["id"])
    assert dq_eval["dimensions"]["disqualifiers"]["score"] >= 65.0

    # Add a second independent source to `good` -> priority rises & delta is explained!
    _add_evidence_and_assessment(
        account_id=good["id"],
        source="sec_edgar",
        activity_type="sec_filing",
        title="Form 10-Q Freight Systems Modernization",
        raw_text="Form 10-Q notes freight invoice reconciliation automation rollout across North America.",
        source_url="https://sec.gov/strong-10q",
        days_ago=2,
        signal_type="Executive Mandate",
        confidence=0.90,
    )

    p2 = client.get(
        "/api/priorities",
        params={"product_profile_id": profile["id"], "limit": 10},
    ).json()
    good_after = p2["recommended"][0]
    assert good_after["previous_priority_score"] == p1["recommended"][0]["priority_score"]
    assert good_after["delta_priority_score"] > 0
    assert any("Evidence" in r for r in good_after["change_reasons"])
