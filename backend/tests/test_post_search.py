"""Unit tests for Pain-First LinkedIn post & comment search payload building and parsing."""

from __future__ import annotations

import pytest

from app.sources import linkedin as post_search
from app.sources.linkedin import (
    build_post_search_payload,
    chunk_target_accounts,
    map_age_days_to_posted_limit,
    parse_post_search_results,
)
from app.sources.utils import (
    canonicalize_linkedin_url,
    extract_title_company_hint,
)


def test_build_post_search_payload_market_wide_vs_book_of_business() -> None:
    market_payload = build_post_search_payload(
        ['"three-way match" OR "invoice reconciliation"', '"freight" "spreadsheets"'],
        max_posts_per_query=20,
        max_age_days=30,
        include_comments=True,
    )
    assert market_payload["searchQueries"] == [
        '"three-way match" OR "invoice reconciliation"',
        '"freight" "spreadsheets"',
    ]
    assert market_payload["maxPosts"] == 20
    assert market_payload["postedLimit"] == "month"
    assert market_payload["scrapeComments"] is True
    assert market_payload["postNestedComments"] is False
    assert "authorsCompanies" not in market_payload

    bob_payload = build_post_search_payload(
        ['"ERP" "manual"'],
        target_accounts=["Academy Sports", "H-E-B", "Sysco", "Dell"],
        max_age_days=90,
        include_comments=False,
    )
    assert bob_payload["authorsCompanies"] == ["Academy Sports", "H-E-B", "Sysco", "Dell"]
    assert bob_payload["postedLimit"] == "3months"
    assert bob_payload["scrapeComments"] is False
    assert "maxComments" not in bob_payload


def test_map_age_days_to_posted_limit_buckets() -> None:
    assert map_age_days_to_posted_limit(1) == "24h"
    assert map_age_days_to_posted_limit(7) == "week"
    assert map_age_days_to_posted_limit(30) == "month"
    assert map_age_days_to_posted_limit(90) == "3months"
    assert map_age_days_to_posted_limit(180) == "6months"
    assert map_age_days_to_posted_limit(365) == "year"


def test_canonicalize_linkedin_url_handles_subdomains_member_ids_and_rejects_companies() -> None:
    assert (
        canonicalize_linkedin_url("https://uk.linkedin.com/in/Jane-Doe-123/?trk=public_profile")
        == "https://www.linkedin.com/in/jane-doe-123"
    )
    assert (
        canonicalize_linkedin_url("https://www.linkedin.com/in/ACoAAABcDefGh123")
        == "https://www.linkedin.com/in/ACoAAABcDefGh123"
    )
    assert canonicalize_linkedin_url("https://www.linkedin.com/company/acme-corp") is None
    assert canonicalize_linkedin_url("https://www.linkedin.com/posts/jane-doe_activity-123") is None


def test_extract_title_company_hint_parses_headline() -> None:
    title, company = extract_title_company_hint("VP of Supply Chain at Academy Sports | Logistics")
    assert title == "VP of Supply Chain"
    assert company == "Academy Sports"

    title2, company2 = extract_title_company_hint("Principal Data Architect @ H-E-B • Cloud")
    assert title2 == "Principal Data Architect"
    assert company2 == "H-E-B"


def test_parse_post_search_results_hydrates_comments_and_skips_company_pages() -> None:
    raw_items = [
        {
            "type": "post",
            "id": "post_1",
            "urn": "urn:li:activity:1001",
            "content": "Our finance team is drowning in manual three-way freight invoice reconciliation every single month.",
            "linkedinUrl": "https://www.linkedin.com/posts/derek-chen_activity-1001",
            "postedAt": {"date": "2026-12-01T12:00:00Z"},
            "author": {
                "type": "profile",
                "name": "Derek Chen",
                "info": "Corporate Controller at Lone Star Distribution | CPA",
                "linkedinUrl": "https://www.linkedin.com/in/Derek-Chen/",
            },
        },
        {
            # Company page post should be ignored as a person post, while its comments can still be linked
            "type": "post",
            "id": "post_co",
            "content": "Why do freight exception workflows still rely on spreadsheets in 2026?",
            "linkedinUrl": "https://www.linkedin.com/posts/freight-weekly_activity-1002",
            "author": {
                "type": "company",
                "name": "Freight Weekly",
                "linkedinUrl": "https://www.linkedin.com/company/freight-weekly",
            },
        },
        {
            # Top-level comment linked back to company post via postId
            "type": "comment",
            "commentUrn": "urn:li:comment:(activity:1002,555)",
            "postId": "post_co",
            "commentary": "Living this exact problem right now—we are actively evaluating exception alert tools this quarter.",
            "postedAt": {"date": "2026-12-03T15:30:00Z"},
            "actor": {
                "name": "Maya Patel",
                "position": "VP of Supply Chain at Academy Sports",
                "linkedinUrl": "https://www.linkedin.com/in/maya-patel",
            },
        },
    ]

    activities, posts_count, comments_count = parse_post_search_results(raw_items)
    assert posts_count == 1
    assert comments_count == 1
    assert len(activities) == 2

    post_act = activities[0]
    assert post_act.activity_type == "post"
    assert post_act.contact_name == "Derek Chen"
    assert post_act.contact_title == "Corporate Controller"
    assert post_act.author_company == "Lone Star Distribution"
    assert post_act.linkedin_url == "https://www.linkedin.com/in/derek-chen"

    comment_act = activities[1]
    assert comment_act.activity_type == "comment"
    assert comment_act.contact_name == "Maya Patel"
    assert comment_act.author_company == "Academy Sports"
    assert comment_act.parent_post_text == "Why do freight exception workflows still rely on spreadsheets in 2026?"


def test_chunk_target_accounts_splits_into_batches_of_5() -> None:
    accounts = [f"Company {i}" for i in range(1, 13)]
    batches = chunk_target_accounts(accounts, chunk_size=5)
    assert [len(b) for b in batches] == [5, 5, 2]
    assert chunk_target_accounts([]) == [[]]


@pytest.mark.asyncio
async def test_search_pain_activities_auto_batches_more_than_5_accounts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APIFY_API_TOKEN", "test-apify-token")
    recorded_batches: list[list[str]] = []

    async def fake_run_post_search(token: str, payload: dict, **kwargs) -> list[dict]:
        assert token == "test-apify-token"
        companies = payload.get("authorsCompanies") or []
        assert len(companies) <= 5
        assert all("," not in c for c in companies)
        recorded_batches.append(companies)
        return []

    monkeypatch.setattr(post_search, "_run_apify_post_search", fake_run_post_search)

    accounts = [f"Texas Corp {i}" for i in range(1, 12)]
    accounts[0] = "Baylor, Scott and White"
    _, telemetry = await post_search.collect_linkedin_signals(
        search_queries=['"legacy" OR "modernization"'],
        target_accounts=accounts,
        mock=False,
    )
    assert telemetry["apify_actor_runs"] == 3
    assert sorted(len(b) for b in recorded_batches) == [1, 5, 5]
