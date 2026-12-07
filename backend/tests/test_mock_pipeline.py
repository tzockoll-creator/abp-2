"""End-to-end tests for Multi-Source Pain-First Mock Mode pipeline, dismiss_reason, CSV export, and triage."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_health_reports_missing_live_keys_and_source_availability_in_test_env(
    client: TestClient,
) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["live_ready"] is False
    assert body["has_serper_key"] is False
    assert body["available_sources"]["linkedin"] is False
    assert body["available_sources"]["jobs"] is False
    assert body["available_sources"]["sec_edgar"] is True
    assert body["available_sources"]["github"] is True
    assert body["remaining_live_scans_today"] == 25


def test_live_scan_without_keys_returns_400_with_missing_key_names(client: TestClient) -> None:
    resp = client.post(
        "/api/scans",
        json={
            "pitch_or_pain": "Automated freight exception management and invoice reconciliation",
            "target_accounts": ["Academy Sports", "H-E-B"],
            "sources": ["linkedin", "jobs"],
            "mock": False,
        },
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert detail["error_code"] == "MISSING_LIVE_KEYS"
    assert "GEMINI_API_KEY" in detail["missing_keys"]
    assert "APIFY_API_TOKEN" in detail["missing_keys"]


def test_full_multi_source_mock_pipeline_all_6_sources_dismiss_reason_and_csv(
    client: TestClient,
) -> None:
    all_sources = ["linkedin", "jobs", "news_blogs", "sec_edgar", "talks", "github"]

    create_resp = client.post(
        "/api/scans?wait=true",
        json={
            "pitch_or_pain": (
                "We automate shipment exception triage, portal tracking, and three-way "
                "invoice reconciliation for supply chain and finance teams."
            ),
            "target_accounts": ["Academy Sports", "H-E-B", "Sysco"],
            "territory_or_focus": "Texas",
            "sources": all_sources,
            "max_posts_per_query": 15,
            "include_comments": True,
            "enrich_winners": True,
            "reuse_within_hours": 24,
            "mock": True,
        },
    )
    assert create_resp.status_code == 200
    scan = create_resp.json()
    scan_id = scan["id"]

    assert scan["status"] == "completed"
    assert scan["current_step"] == "completed"
    assert scan["account_name"] == "Texas (3 accounts)"
    assert scan["enabled_sources"] == all_sources
    assert len(scan["search_queries"]) >= 3
    assert len(scan["contacts"]) >= 4

    stats = scan["stats"]
    # Verify all 6 sources collected mock items at $0 spend
    for src in all_sources:
        assert stats["source_counts"][src] >= 1

    # Verify Scan 9 deterministic precision gates fired on mock fixture
    assert stats["duplicates_dropped"] >= 1
    assert stats["stale_dropped"] >= 1
    assert stats["noise_dropped"] >= 4
    assert stats["off_target_dropped"] >= 1  # Charles Schwab commenter dropped before LLM
    assert stats["persona_dropped"] >= 1  # Area Sales Director dropped before LLM
    assert stats["high_intent_signals"] >= 8
    assert stats["winners_enriched"] >= 3

    # Idempotency cache reuses matching multi-source scan
    cached_resp = client.post(
        "/api/scans?wait=true",
        json={
            "pitch_or_pain": (
                "We automate shipment exception triage, portal tracking, and three-way "
                "invoice reconciliation for supply chain and finance teams."
            ),
            "target_accounts": ["Sysco", "Academy Sports", "H-E-B"],
            "territory_or_focus": "Texas",
            "sources": list(reversed(all_sources)),
            "max_posts_per_query": 15,
            "include_comments": True,
            "enrich_winners": True,
            "reuse_within_hours": 24,
            "mock": True,
        },
    )
    assert cached_resp.status_code == 200
    assert cached_resp.json()["id"] == scan_id
    assert cached_resp.json()["reused_existing"] is True

    # Query signals across both person & account scopes
    sig_resp = client.get(
        "/api/signals",
        params={"scan_id": scan_id, "min_confidence": 0.75, "status": "new"},
    )
    assert sig_resp.status_code == 200
    signals = sig_resp.json()
    sources_returned = {s["source"] for s in signals}
    scopes_returned = {s["scope"] for s in signals}
    assert {"linkedin", "jobs", "news_blogs", "sec_edgar", "talks", "github"} <= sources_returned
    assert scopes_returned == {"person", "account"}

    # Source filter query works cleanly
    sec_only = client.get("/api/signals", params={"scan_id": scan_id, "source": "sec_edgar"}).json()
    assert len(sec_only) >= 1
    assert all(s["source"] == "sec_edgar" and s["scope"] == "account" for s in sec_only)

    # Dismiss with structured dismiss_reason & verify persistence + restore clearing
    first_sig = signals[0]
    dismiss_resp = client.patch(
        f"/api/signals/{first_sig['id']}",
        json={
            "status": "dismissed",
            "dismiss_reason": "Wrong persona",
            "agent_notes": "Logged as negative training example.",
        },
    )
    assert dismiss_resp.status_code == 200
    dismissed = dismiss_resp.json()
    assert dismissed["status"] == "dismissed"
    assert dismissed["dismiss_reason"] == "Wrong persona"
    assert dismissed["agent_notes"] == "Logged as negative training example."

    # CSV export includes source, scope, item_title, and dismiss_reason columns
    csv_resp = client.get(f"/api/signals/export.csv?scan_id={scan_id}&min_confidence=0.75")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "source" in csv_resp.text
    assert "dismiss_reason" in csv_resp.text
    assert "Wrong persona" in csv_resp.text

    # Restoring to 'new' clears dismiss_reason while preserving agent_notes
    restore_resp = client.patch(
        f"/api/signals/{first_sig['id']}",
        json={"status": "new"},
    )
    assert restore_resp.status_code == 200
    assert restore_resp.json()["dismiss_reason"] is None
    assert restore_resp.json()["agent_notes"] == "Logged as negative training example."


def test_market_wide_and_legacy_account_name_mock_scans_work(client: TestClient) -> None:
    mw_resp = client.post(
        "/api/scans?wait=true",
        json={
            "pitch_or_pain": "Automating ERP integrations and order operations",
            "sources": ["linkedin"],
            "mock": True,
        },
    )
    assert mw_resp.status_code == 200
    mw_scan = mw_resp.json()
    assert mw_scan["status"] == "completed"
    assert mw_scan["account_name"] == "Market-Wide"
    assert mw_scan["stats"]["high_intent_signals"] >= 3

    legacy_resp = client.post(
        "/api/scans",
        json={
            "account_name": "RepeatCo",
            "pitch_or_pain": "Automating ERP integrations and order operations",
            "max_contacts": 5,
            "mock": True,
        },
    )
    assert legacy_resp.status_code == 202
    scan_id = legacy_resp.json()["id"]
    detail = client.get(f"/api/scans/{scan_id}").json()
    assert detail["status"] == "completed"
    assert detail["account_name"] == "RepeatCo"
    assert detail["target_accounts"] == ["RepeatCo"]
    assert detail["stats"]["high_intent_signals"] >= 3
