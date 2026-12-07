"""Phase 1 Acceptance Test Suite (Parts A, B, C, D, E, F).

Verifies all 8 Phase 1 acceptance criteria:
1. Mock scans make zero provider calls even with credentials configured.
2. Empty model evaluations never create mock-scored live signals.
3. All 50 requested accounts reach every applicable enabled collector.
4. A new lead remains accessible when 200 higher-scoring reviewed leads exist.
5. A 501-record export contains all 501 records.
6. Changed request options produce appropriate cache misses (+ evidence stored once across pitches/versions).
7. Restarted applications identify interrupted scans & recover without duplicate paid Apify jobs.
8. Cancellation, bounded retries, and configurable daily spend limits work as specified.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.pipeline import apify_client, classifier, gemini_client, pain_queries, runner
from app.schemas import BatchSignalEvaluation, PainQueryPlan, RawSignalItem
from app.sources import github, jobs, linkedin, news, sec_edgar, serper_client, talks


def test_1_mock_scan_makes_zero_provider_calls_even_with_credentials_configured(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance #1: Mock scans make zero provider calls even when all live keys are set."""
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setenv("APIFY_API_TOKEN", "fake-apify-token")
    monkeypatch.setenv("SERPER_API_KEY", "fake-serper-key")
    monkeypatch.setenv("GITHUB_TOKEN", "fake-github-token")

    def _forbid(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("External provider call must NEVER execute in Mock Mode!")

    async def _forbid_async(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("External async provider call must NEVER execute in Mock Mode!")

    monkeypatch.setattr(gemini_client, "call_gemini_with_retry", _forbid_async)
    monkeypatch.setattr(pain_queries, "call_gemini_with_retry", _forbid_async)
    monkeypatch.setattr(classifier, "call_gemini_with_retry", _forbid_async)
    monkeypatch.setattr(apify_client, "run_apify_actor_async", _forbid_async)
    monkeypatch.setattr(serper_client, "serper_query", _forbid_async)
    monkeypatch.setattr(httpx.AsyncClient, "get", _forbid_async)
    monkeypatch.setattr(httpx.AsyncClient, "post", _forbid_async)

    resp = client.post(
        "/api/scans?wait=true",
        json={
            "pitch_or_pain": "Automating freight invoice reconciliation and exception alerts",
            "target_accounts": ["Academy Sports", "H-E-B", "Sysco"],
            "sources": ["linkedin", "jobs", "news_blogs", "sec_edgar", "talks", "github"],
            "enrich_winners": True,
            "mock": True,
        },
    )
    assert resp.status_code == 200
    scan = resp.json()
    assert scan["status"] == "completed"
    assert scan["cost_estimate_usd"] == 0.0
    assert scan["stats"]["gemini_requests"] == 0
    assert scan["stats"]["apify_actor_runs"] == 0
    assert scan["stats"]["serper_requests"] == 0
    assert scan["stats"]["sec_requests"] == 0
    assert scan["stats"]["github_requests"] == 0


async def test_2_empty_live_model_evaluations_never_create_mock_scored_live_signals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance #2: Empty model evaluations never create mock-scored live signals."""
    monkeypatch.setenv("GEMINI_API_KEY", "fake-live-gemini-key")

    def _empty_gemini_batch(*args: Any, **kwargs: Any) -> BatchSignalEvaluation:
        return BatchSignalEvaluation(evaluations=[])

    monkeypatch.setattr(classifier, "_score_batch_gemini_sync", _empty_gemini_batch)

    item = RawSignalItem(
        urn="urn:li:activity:live-empty-eval-1",
        source="linkedin",
        scope="person",
        activity_type="post",
        target_account="Academy Sports",
        text=(
            "We are actively evaluating automated freight invoice reconciliation tools "
            "because manual spreadsheets are slowing down our month-end close every week."
        ),
        post_url="https://www.linkedin.com/feed/update/urn:li:activity:live-empty-eval-1",
        published_at=datetime.now(timezone.utc).isoformat(),
        contact_name="Morgan Vance",
        contact_title="VP Supply Chain",
        author_company="Academy Sports",
        linkedin_url="https://www.linkedin.com/in/morgan-vance",
    )

    scored, calls = await classifier.classify_activities(
        [item],
        account_name="Academy Sports",
        pitch_or_pain="Automated freight invoice reconciliation",
        pain_indicators=["Manual freight invoice reconciliation"],
        mock=False,
        allow_mock_fallback=False,
    )
    assert calls == 1
    assert scored == []


async def test_3_all_50_requested_accounts_reach_every_applicable_collector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance #3: All 50 requested accounts reach every applicable enabled collector."""
    monkeypatch.setenv("APIFY_API_TOKEN", "fake-apify")
    monkeypatch.setenv("SERPER_API_KEY", "fake-serper")
    monkeypatch.setenv("GITHUB_TOKEN", "fake-gh")

    accounts_50 = [f"EnterpriseCo{i:02d}" for i in range(1, 51)]

    # 1. LinkedIn (batched in groups of 5 -> 10 batches covering all 50)
    li_seen: set[str] = set()

    async def fake_li(token: str, payload: dict[str, Any], **kwargs: Any) -> list[dict[str, Any]]:
        for c in payload.get("authorsCompanies") or []:
            li_seen.add(c)
        return []

    monkeypatch.setattr(linkedin, "_run_apify_post_search", fake_li)
    await linkedin.collect_linkedin_signals(
        search_queries=['"modernization" OR "legacy"'],
        target_accounts=accounts_50,
        mock=False,
    )
    assert li_seen == set(accounts_50)

    # 2. Jobs (Serper)
    jobs_seen: set[str] = set()

    async def fake_jobs_serper(client: Any, api_key: str, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        for acct in accounts_50:
            if f'"{acct}"' in query:
                jobs_seen.add(acct)
        return []

    monkeypatch.setattr(jobs, "serper_query", fake_jobs_serper)
    await jobs.collect_job_signals(target_accounts=accounts_50, pain_keywords=["ERP"], mock=False)
    assert jobs_seen == set(accounts_50)

    # 3. News & Blogs (Serper)
    news_seen: set[str] = set()

    async def fake_news_serper(client: Any, api_key: str, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        for acct in accounts_50:
            if f'"{acct}"' in query:
                news_seen.add(acct)
        return []

    monkeypatch.setattr(news, "serper_query", fake_news_serper)
    await news.collect_news_and_blog_signals(target_accounts=accounts_50, pain_keywords=["AI"], mock=False)
    assert news_seen == set(accounts_50)

    # 4. Talks & YouTube (Serper)
    talks_seen: set[str] = set()

    async def fake_talks_serper(client: Any, api_key: str, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        for acct in accounts_50:
            if f'"{acct}"' in query:
                talks_seen.add(acct)
        return []

    monkeypatch.setattr(talks, "serper_query", fake_talks_serper)
    await talks.collect_talk_signals(target_accounts=accounts_50, mock=False)
    assert talks_seen == set(accounts_50)

    # 5. SEC EDGAR & Earnings
    sec_seen: set[str] = set()

    async def fake_sec_tickers(client: Any, headers: Any, limiter: Any) -> tuple[dict[str, Any], int]:
        return {}, 0

    async def fake_sec_serper(client: Any, api_key: str, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        for acct in accounts_50:
            if f'"{acct}"' in query:
                sec_seen.add(acct)
        return []

    monkeypatch.setattr(sec_edgar, "_load_sec_tickers", fake_sec_tickers)
    monkeypatch.setattr(sec_edgar, "serper_query", fake_sec_serper)
    await sec_edgar.collect_sec_and_earnings_signals(
        target_accounts=accounts_50, pain_keywords=["AI"], mock=False
    )
    assert sec_seen == set(accounts_50)

    # 6. GitHub
    gh_seen: set[str] = set()

    async def fake_gh_discover(client: Any, headers: Any, account_name: str) -> tuple[None, int]:
        gh_seen.add(account_name)
        return None, 1

    monkeypatch.setattr(github, "_discover_github_org", fake_gh_discover)
    await github.collect_github_signals(target_accounts=accounts_50, mock=False)
    assert gh_seen == set(accounts_50)


def _seed_signals_bulk(scan_id: int, specs: list[tuple[str, float, str]]) -> None:
    contacts = db.insert_contacts(
        scan_id,
        [
            {
                "name": "Casey Morgan",
                "title": "VP Finance",
                "company": "ScaleCo",
                "linkedin_url": "https://www.linkedin.com/in/casey-morgan-bulk",
            }
        ],
    )
    cid = contacts[0]["id"]
    acts = []
    sigs = []
    for i, (source, conf, status) in enumerate(specs):
        urn = f"bulk:{scan_id}:{i}"
        acts.append(
            {
                "urn": urn,
                "contact_id": cid,
                "source": source,
                "scope": "person",
                "account_name": "ScaleCo",
                "activity_type": "post",
                "text": f"Bulk signal #{i} text body with sufficient length for export.",
                "post_url": f"https://example.com/bulk/{i}",
                "published_at": "2026-12-01T00:00:00Z",
            }
        )
        sigs.append(
            {
                "activity_urn": urn,
                "source": source,
                "scope": "person",
                "is_relevant": True,
                "confidence": conf,
                "signal_type": "Active Evaluation",
                "reasoning": "Matched pain",
                "evidence_quote": f"Bulk signal #{i}",
                "quote_verified": True,
                "suggested_angle": f"Angle #{i}",
                "linkedin_note": f"Note #{i}",
                "status": status,
            }
        )
    db.upsert_activities(acts)
    db.insert_signals(scan_id, sigs)


def test_4_new_lead_accessible_when_200_higher_scoring_reviewed_leads_exist(
    client: TestClient,
) -> None:
    """Acceptance #4: A new lead remains accessible when 200 higher-scoring reviewed leads exist."""
    scan_id = db.create_scan(
        account_name="ScaleCo",
        account_domain=None,
        pitch_or_pain="Invoice reconciliation",
        mode="mock",
        enabled_sources=["linkedin"],
    )
    specs = [("linkedin", 0.98, "reviewed") for _ in range(200)] + [("linkedin", 0.76, "new")]
    _seed_signals_bulk(scan_id, specs)

    page = client.get(
        "/api/signals/page",
        params={"scan_id": scan_id, "status": "new", "limit": 50, "offset": 0},
    ).json()
    assert page["total"] == 1
    assert len(page["items"]) == 1
    assert page["items"][0]["status"] == "new"
    assert page["items"][0]["confidence"] == 0.76
    assert page["status_counts"]["reviewed"] == 200
    assert page["status_counts"]["new"] == 1
    assert page["status_counts"]["all"] == 201


def test_5_export_501_records_contains_all_501_records(client: TestClient) -> None:
    """Acceptance #5: A 501-record export contains all 501 records."""
    scan_id = db.create_scan(
        account_name="ScaleCo",
        account_domain=None,
        pitch_or_pain="Invoice reconciliation",
        mode="mock",
        enabled_sources=["linkedin"],
    )
    _seed_signals_bulk(scan_id, [("linkedin", 0.85, "new") for _ in range(501)])

    resp = client.get("/api/signals/export.csv", params={"scan_id": scan_id})
    assert resp.status_code == 200
    rows = list(csv.reader(io.StringIO(resp.text)))
    assert len(rows) == 502  # 1 header + 501 data rows


def test_6_changed_request_options_produce_cache_misses_and_separate_pitch_assessments(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance #6 & Part E: Full request fingerprinting + evidence stored once across pitches/versions."""
    base_payload = {
        "pitch_or_pain": "Automated freight invoice reconciliation and exception alerts",
        "target_accounts": ["Academy Sports", "H-E-B"],
        "account_domain": "academy.com",
        "territory_or_focus": "Texas",
        "sources": ["linkedin", "jobs"],
        "github_orgs": {"Academy Sports": "academy-eng"},
        "max_posts_per_query": 15,
        "include_comments": True,
        "enrich_winners": False,
        "max_age_days": 90,
        "reuse_within_hours": 24,
        "mock": True,
    }

    base_scan = client.post("/api/scans?wait=true", json=base_payload).json()
    base_id = base_scan["id"]
    assert base_scan["request_fingerprint"]
    assert base_scan["request_payload"]["max_age_days"] == 90
    assert base_scan["request_payload"]["github_orgs"] == {"academy sports": "academy-eng"}

    # Identical options with reordered accounts/sources -> cache HIT
    reordered = dict(base_payload)
    reordered["target_accounts"] = ["H-E-B", "Academy Sports"]
    reordered["sources"] = ["jobs", "linkedin"]
    hit_scan = client.post("/api/scans?wait=true", json=reordered).json()
    assert hit_scan["id"] == base_id
    assert hit_scan["reused_existing"] is True

    # Every behavior-changing option MUST produce a cache MISS
    mutations: list[dict[str, Any]] = [
        {"max_age_days": 30},
        {"include_comments": False},
        {"enrich_winners": True},
        {"max_posts_per_query": 25},
        {"github_orgs": {"Academy Sports": "different-org"}},
        {"account_domain": "heb.com"},
        {"sources": ["linkedin"]},
    ]
    for delta in mutations:
        variant = {**base_payload, **delta}
        res = client.post("/api/scans?wait=true", json=variant).json()
        assert res["id"] != base_id, f"Expected cache miss for mutation {delta}"
        assert res["reused_existing"] is False

    # Changing SCORING_VERSION also produces a cache miss
    monkeypatch.setenv("SCORING_VERSION", "v3")
    version_res = client.post("/api/scans?wait=true", json=base_payload).json()
    assert version_res["id"] != base_id
    assert version_res["reused_existing"] is False
    assert version_res["scoring_version"] == "v3"

    # Evidence stored once in `activities`, separate assessments per pitch/scoring version
    shared_urn = "urn:evidence:shared:1"
    pitch_a = db.compute_pitch_fingerprint("Pitch A: freight reconciliation")
    pitch_b = db.compute_pitch_fingerprint("Pitch B: ERP modernization")

    scan_a = db.create_scan(
        account_name="Academy Sports",
        account_domain=None,
        pitch_or_pain="Pitch A: freight reconciliation",
        mode="live",
        enabled_sources=["jobs"],
        scoring_version="v2",
    )
    scan_b = db.create_scan(
        account_name="Academy Sports",
        account_domain=None,
        pitch_or_pain="Pitch B: ERP modernization",
        mode="live",
        enabled_sources=["jobs"],
        scoring_version="v2",
    )
    db.upsert_activities(
        [
            {
                "urn": shared_urn,
                "contact_id": None,
                "source": "jobs",
                "scope": "account",
                "account_name": "Academy Sports",
                "activity_type": "job_posting",
                "text": "Hiring ERP and freight systems engineer to eliminate manual spreadsheets.",
                "post_url": "https://jobs.example.com/shared-1",
                "published_at": "2026-12-01T00:00:00Z",
            }
        ]
    )
    eval_row = {
        "activity_urn": shared_urn,
        "source": "jobs",
        "scope": "account",
        "is_relevant": True,
        "confidence": 0.9,
        "signal_type": "Funded Hiring",
        "reasoning": "Matches pitch",
        "evidence_quote": "eliminate manual spreadsheets",
        "quote_verified": True,
        "suggested_angle": "Opener",
        "linkedin_note": "Note",
    }
    db.insert_signals(scan_a, [eval_row], pitch_fingerprint=pitch_a, scoring_version="v2")

    # Same pitch + same version -> already assessed!
    assert shared_urn in db.get_assessed_activity_urns(
        [shared_urn], pitch_fingerprint=pitch_a, scoring_version="v2"
    )
    # Different pitch -> NOT yet assessed (permitted separate assessment!)
    assert shared_urn not in db.get_assessed_activity_urns(
        [shared_urn], pitch_fingerprint=pitch_b, scoring_version="v2"
    )
    # Same pitch + newer scoring version -> NOT yet assessed!
    assert shared_urn not in db.get_assessed_activity_urns(
        [shared_urn], pitch_fingerprint=pitch_a, scoring_version="v3"
    )

    db.insert_signals(scan_b, [eval_row], pitch_fingerprint=pitch_b, scoring_version="v2")
    with db.get_db() as conn:
        act_cnt = conn.execute("SELECT COUNT(*) FROM activities WHERE urn = ?", (shared_urn,)).fetchone()[0]
        sig_cnt = conn.execute("SELECT COUNT(*) FROM signals WHERE activity_urn = ?", (shared_urn,)).fetchone()[0]
    assert act_cnt == 1  # Evidence stored once
    assert sig_cnt == 2  # Two separate assessments for Pitch A and Pitch B


def test_7_restarted_app_identifies_interrupted_scans_and_recovers_without_duplicate_apify_job(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance #7 & Part F: Startup detects interrupted scans; recovery reuses existing Apify run."""
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini")
    monkeypatch.setenv("APIFY_API_TOKEN", "fake-apify")

    # Simulate a live scan that was mid-flight with a persisted Apify run_id when the process crashed
    scan_id = db.create_scan(
        account_name="Academy Sports",
        account_domain=None,
        pitch_or_pain="Automated freight invoice reconciliation",
        mode="live",
        target_accounts=["Academy Sports"],
        enabled_sources=["linkedin"],
        request_payload={
            "mode": "live",
            "max_posts_per_query": 15,
            "max_age_days": 90,
            "include_comments": True,
        },
    )
    db.update_scan_progress(
        scan_id,
        status="running",
        current_step="searching_posts",
        search_queries=['"freight" ("spreadsheet" OR "manual")'],
        pain_indicators=["Manual freight reconciliation"],
    )
    db.record_provider_run(
        scan_id,
        "linkedin:batch:0",
        {
            "provider": "apify",
            "actor": "harvestapi~linkedin-post-search",
            "run_id": "apify-existing-run-999",
            "dataset_id": "ds-existing-999",
            "status": "RUNNING",
        },
    )

    # Simulate application restart via TestClient lifespan startup
    with TestClient(app) as restarted_client:
        health = restarted_client.get("/api/health").json()
        assert health["interrupted_scans_count"] == 1

        interrupted = restarted_client.get(f"/api/scans/{scan_id}").json()
        assert interrupted["status"] == "interrupted"
        assert interrupted["heartbeat_at"] is not None
        assert interrupted["provider_runs"]["linkedin:batch:0"]["run_id"] == "apify-existing-run-999"

        # Now recover via /retry?wait=true and PROVE Apify POST /acts/.../runs is NEVER called again
        post_starts: list[str] = []
        resumed_polls: list[str] = []

        def mock_handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if request.method == "POST" and "/acts/" in url and url.endswith("/runs"):
                post_starts.append(url)
                raise AssertionError("Recovery MUST NOT start a duplicate paid Apify job!")
            if request.method == "GET" and "/actor-runs/apify-existing-run-999" in url:
                resumed_polls.append(url)
                return httpx.Response(
                    200,
                    json={"data": {"id": "apify-existing-run-999", "status": "SUCCEEDED", "defaultDatasetId": "ds-existing-999"}},
                )
            if request.method == "GET" and "/datasets/ds-existing-999/items" in url:
                return httpx.Response(200, json=[])
            return httpx.Response(404, json={"error": "unexpected"})

        real_async_client = httpx.AsyncClient
        monkeypatch.setattr(
            linkedin.httpx,
            "AsyncClient",
            lambda **kw: real_async_client(transport=httpx.MockTransport(mock_handler)),
        )

        recovered = restarted_client.post(f"/api/scans/{scan_id}/retry?wait=true", json={})
        assert recovered.status_code == 200
        body = recovered.json()
        assert body["status"] == "completed"
        assert body["retry_count"] == 1
        assert post_starts == []
        assert len(resumed_polls) >= 1
        assert body["stats"]["apify_actor_runs"] == 0  # Resumed, not duplicated


def test_8_cancellation_bounded_retries_and_daily_spend_limits(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Part F: Cancellation semantics, bounded retries (409), and configurable daily spend cap (429)."""
    # 1. Cancel a queued scan cleanly
    queued_id = db.create_scan(
        account_name="CancelCo",
        account_domain=None,
        pitch_or_pain="Invoice automation",
        mode="mock",
        enabled_sources=["jobs"],
    )
    cancel_resp = client.post(f"/api/scans/{queued_id}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"
    assert cancel_resp.json()["cancel_requested"] is True

    # 2. Bounded retries: max_retries=2 allows 2 retries, 3rd returns 409 MAX_RETRIES_EXCEEDED
    bounded_id = db.create_scan(
        account_name="RetryCo",
        account_domain=None,
        pitch_or_pain="Invoice automation",
        mode="mock",
        enabled_sources=["jobs"],
        max_retries=2,
    )
    r1 = client.post(f"/api/scans/{bounded_id}/retry?wait=true", json={})
    assert r1.status_code == 200
    assert r1.json()["retry_count"] == 1

    r2 = client.post(f"/api/scans/{bounded_id}/retry?wait=true", json={})
    assert r2.status_code == 200
    assert r2.json()["retry_count"] == 2

    r3 = client.post(f"/api/scans/{bounded_id}/retry?wait=true", json={})
    assert r3.status_code == 409
    assert r3.json()["detail"]["error_code"] == "MAX_RETRIES_EXCEEDED"

    # 3. Configurable daily spend limit rejects live scans with 429 DAILY_SPEND_LIMIT_EXCEEDED
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini")
    monkeypatch.setenv("APIFY_API_TOKEN", "fake-apify")
    monkeypatch.setenv("MAX_DAILY_ESTIMATED_SPEND_USD", "0.10")

    prior_live_id = db.create_scan(
        account_name="SpendCo",
        account_domain=None,
        pitch_or_pain="Invoice automation",
        mode="live",
        enabled_sources=["linkedin"],
    )
    db.update_scan_progress(prior_live_id, status="completed", cost_estimate_usd=0.15)

    spend_resp = client.post(
        "/api/scans",
        json={
            "pitch_or_pain": "Invoice automation for finance teams",
            "target_accounts": ["SpendCo"],
            "sources": ["linkedin"],
            "mock": False,
        },
    )
    assert spend_resp.status_code == 429
    assert spend_resp.json()["detail"]["error_code"] == "DAILY_SPEND_LIMIT_EXCEEDED"
