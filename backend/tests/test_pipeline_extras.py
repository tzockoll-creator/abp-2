"""Additional unit tests for classifier persona back-in, vendor demotion, winner enrichment, DB migration, and Apify polling retries."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import httpx
import pytest

from app import db
from app.pipeline import apify_client, classifier, enricher, gemini_client
from app.schemas import BatchItemEvaluation, BatchSignalEvaluation, RawActivity


@pytest.mark.asyncio
async def test_classifier_uses_configured_gemini_model_and_demotes_vendor_agency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-custom-test-model")

    captured_models: list[str] = []

    def fake_score_batch(
        api_key: str,
        batch: list[RawActivity],
        account_name: str,
        pitch_or_pain: str,
        pain_indicators: list[str],
        ideal_personas=None,
        target_accounts=None,
        territory_or_focus=None,
        model: str = "",
    ) -> BatchSignalEvaluation:
        assert api_key == "test-gemini-key"
        captured_models.append(model)
        return BatchSignalEvaluation(
            evaluations=[
                BatchItemEvaluation(
                    activity_urn=batch[0].urn,
                    is_relevant=True,
                    confidence=0.91,
                    signal_type="Active Evaluation",
                    reasoning="Explicit workflow pain.",
                    evidence_quote=batch[0].text,
                    suggested_angle="Reach out about invoice automation.",
                    linkedin_note="Hi Alex — saw your post on invoice automation!",
                    author_role_fit="Decision Maker",
                    inferred_title="Corporate Controller",
                    inferred_company="Acme Corp",
                    persona_rationale="Directly owns invoice reconciliation.",
                ),
                BatchItemEvaluation(
                    activity_urn=batch[1].urn,
                    # Even if LLM mistakenly marks relevant=True with high confidence,
                    # Vendor/Agency post-processing guard must demote it.
                    is_relevant=True,
                    confidence=0.85,
                    signal_type="Active Pain",
                    reasoning="Mentions invoice pain while pitching their own SaaS.",
                    evidence_quote=batch[1].text,
                    suggested_angle="Skip.",
                    linkedin_note="Skip.",
                    author_role_fit="Vendor/Agency",
                    inferred_title="Founder",
                    inferred_company="CompetitorAI",
                    persona_rationale="Competing SaaS founder.",
                ),
            ]
        )

    monkeypatch.setattr(classifier, "_score_batch_gemini_sync", fake_score_batch)

    buyer_item = RawActivity(
        urn="urn:li:activity:999",
        contact_name="Alex Rivera",
        contact_title="Controller",
        author_headline="Corporate Controller at Acme Corp",
        linkedin_url="https://www.linkedin.com/in/alex-rivera",
        activity_type="post",
        post_url="https://www.linkedin.com/feed/update/urn:li:activity:999",
        text="We are actively evaluating three-way invoice matching automation this quarter.",
    )
    vendor_item = RawActivity(
        urn="urn:li:activity:1000",
        contact_name="Sam Founder",
        contact_title="Founder",
        author_headline="Founder at CompetitorAI",
        linkedin_url="https://www.linkedin.com/in/sam-founder",
        activity_type="post",
        post_url="https://www.linkedin.com/feed/update/urn:li:activity:1000",
        text="Everyone struggles with three-way invoice matching—that is why we built CompetitorAI.",
    )
    scored, calls = await classifier.classify_activities(
        [buyer_item, vendor_item],
        account_name="Market-Wide",
        pitch_or_pain="Automated three-way invoice matching",
        pain_indicators=["manual invoice matching"],
        allow_mock_fallback=False,
    )
    assert calls == 1
    assert captured_models == ["gemini-custom-test-model"]
    assert len(scored) == 2

    assert scored[0]["is_relevant"] is True
    assert scored[0]["confidence"] == 0.91
    assert scored[0]["author_role_fit"] == "Decision Maker"
    assert scored[0]["inferred_company"] == "Acme Corp"

    assert scored[1]["author_role_fit"] == "Vendor/Agency"
    assert scored[1]["is_relevant"] is False
    assert scored[1]["confidence"] <= 0.20
    assert scored[1]["signal_type"] == "Vendor Pitch"


@pytest.mark.asyncio
async def test_enrich_winner_profiles_calls_apify_profile_scraper_and_extracts_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APIFY_API_TOKEN", "test-apify-token")
    captured_urls: list[str] = []

    async def fake_profile_scraper(token: str, urls: list[str], **kwargs) -> list[dict]:
        assert token == "test-apify-token"
        captured_urls.extend(urls)
        return [
            {
                "publicIdentifier": "maya-patel",
                "headline": "VP of Supply Chain at Academy Sports + Outdoors",
                "currentPosition": [
                    {"title": "VP of Supply Chain", "companyName": "Academy Sports + Outdoors"}
                ],
                "location": {"linkedinText": "Greater Houston, Texas"},
            }
        ]

    monkeypatch.setattr(enricher, "_run_apify_profile_scraper", fake_profile_scraper)

    enriched, runs = await enricher.enrich_winner_profiles(
        [
            {"linkedin_url": "https://www.linkedin.com/in/Maya-Patel/"},
            {"linkedin_url": "https://uk.linkedin.com/in/maya-patel"},  # duplicate should dedup
        ],
        mock=False,
    )
    assert runs == 1
    assert captured_urls == ["https://www.linkedin.com/in/maya-patel"]
    assert enriched["https://www.linkedin.com/in/maya-patel"]["company"] == "Academy Sports + Outdoors"
    assert enriched["https://www.linkedin.com/in/maya-patel"]["location"] == "Greater Houston, Texas"


def test_init_db_migrates_legacy_sqlite_schema_idempotently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy_db = tmp_path / "legacy.db"
    monkeypatch.setenv("SIGNAL_WATCH_DB_PATH", str(legacy_db))

    # Create pre-Pain-First tables without the new columns
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE scans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_name TEXT NOT NULL,
            account_domain TEXT,
            pitch_or_pain TEXT NOT NULL,
            target_titles_json TEXT NOT NULL DEFAULT '[]',
            pain_indicators_json TEXT NOT NULL DEFAULT '[]',
            mode TEXT NOT NULL,
            status TEXT NOT NULL,
            current_step TEXT NOT NULL,
            step_detail TEXT,
            stats_json TEXT NOT NULL DEFAULT '{}',
            error_message TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scan_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            title TEXT NOT NULL,
            linkedin_url TEXT NOT NULL,
            snippet TEXT,
            last_checked_at TEXT
        );
        CREATE TABLE activities (
            urn TEXT PRIMARY KEY,
            contact_id INTEGER NOT NULL,
            activity_type TEXT NOT NULL,
            text TEXT NOT NULL,
            parent_post_text TEXT,
            post_url TEXT NOT NULL,
            published_at TEXT,
            fetched_at TEXT NOT NULL
        );
        CREATE TABLE signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scan_id INTEGER NOT NULL,
            activity_urn TEXT NOT NULL,
            is_relevant INTEGER NOT NULL,
            confidence REAL NOT NULL,
            signal_type TEXT NOT NULL,
            reasoning TEXT NOT NULL DEFAULT '',
            evidence_quote TEXT NOT NULL,
            quote_verified INTEGER NOT NULL DEFAULT 1,
            suggested_angle TEXT NOT NULL,
            linkedin_note TEXT NOT NULL DEFAULT '',
            agent_notes TEXT,
            status TEXT NOT NULL DEFAULT 'new',
            created_at TEXT NOT NULL
        );
        """
    )
    conn.commit()
    conn.close()

    # Running init_db twice must migrate cleanly and stay idempotent
    db.init_db()
    db.init_db()

    with db.get_db() as migrated:
        scan_cols = {r["name"] for r in migrated.execute("PRAGMA table_info(scans)").fetchall()}
        contact_cols = {r["name"] for r in migrated.execute("PRAGMA table_info(contacts)").fetchall()}
        act_info = {r["name"]: dict(r) for r in migrated.execute("PRAGMA table_info(activities)").fetchall()}
        signal_cols = {r["name"] for r in migrated.execute("PRAGMA table_info(signals)").fetchall()}

    assert {"target_accounts_json", "search_queries_json", "territory_or_focus", "enabled_sources_json", "enrich_winners"} <= scan_cols
    assert {"company", "location", "persona_fit", "enriched"} <= contact_cols
    assert act_info["contact_id"]["notnull"] == 0
    assert {"source", "scope", "account_name", "item_title"} <= set(act_info.keys())
    assert {"source", "scope", "author_role_fit", "inferred_company", "persona_rationale", "dismiss_reason"} <= signal_cols


@pytest.mark.asyncio
async def test_apify_poller_recovers_from_transient_read_timeout() -> None:
    poll_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_calls
        if request.method == "POST" and request.url.path.endswith("/runs"):
            return httpx.Response(
                201,
                json={"data": {"id": "run_123", "status": "RUNNING", "defaultDatasetId": "ds_123"}},
            )
        if request.method == "GET" and request.url.path.endswith("/actor-runs/run_123"):
            poll_calls += 1
            if poll_calls <= 2:
                raise httpx.ReadTimeout("", request=request)
            return httpx.Response(
                200,
                json={"data": {"id": "run_123", "status": "SUCCEEDED", "defaultDatasetId": "ds_123"}},
            )
        if request.method == "GET" and request.url.path.endswith("/datasets/ds_123/items"):
            return httpx.Response(200, json=[{"id": "item_1"}])
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    progress_messages: list[str] = []
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        items = await apify_client.run_apify_actor_async(
            client,
            "test-token",
            "harvestapi~linkedin-post-search",
            {"searchQueries": ['"invoice reconciliation"']},
            label="post search",
            progress_cb=progress_messages.append,
            poll_interval=0.01,
            max_wait_seconds=5.0,
        )

    assert poll_calls == 3
    assert items == [{"id": "item_1"}]
    assert any("ReadTimeout" in msg for msg in progress_messages)


@pytest.mark.asyncio
async def test_gemini_retry_fails_over_to_fallback_model_on_503() -> None:
    calls: list[str] = []

    def flaky_gemini(model_name: str) -> str:
        calls.append(model_name)
        if model_name == "gemini-3.5-flash-lite":
            raise RuntimeError("503 UNAVAILABLE. This model is currently experiencing high demand.")
        return f"ok:{model_name}"

    progress: list[str] = []
    result = await gemini_client.call_gemini_with_retry(
        flaky_gemini,
        primary_model="gemini-3.5-flash-lite",
        label="Scoring",
        max_attempts_per_model=2,
        base_delay_seconds=0.01,
        progress_cb=progress.append,
    )
    assert result == "ok:gemini-3.5-flash"
    assert calls == ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash"]
    assert any("switching to gemini-3.5-flash" in m for m in progress)
