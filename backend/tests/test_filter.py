"""Unit tests for Stage 3 URN dedup, recency cutoff, <10w, boilerplate, and vendor pre-filtering."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.pipeline.filter import (
    deduplicate_by_urn,
    filter_activities,
    is_boilerplate_or_short,
    is_vendor_pitch_or_lead_magnet,
)
from app.schemas import RawActivity


def _make_activity(
    urn: str,
    text: str,
    days_ago: int = 3,
    headline: str = "VP Operations at Acme Corp",
) -> RawActivity:
    published = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    return RawActivity(
        urn=urn,
        contact_id=1,
        contact_name="Test Buyer",
        contact_title="VP Operations",
        author_headline=headline,
        linkedin_url="https://www.linkedin.com/in/test-buyer",
        activity_type="comment",
        text=text,
        post_url=f"https://www.linkedin.com/feed/update/{urn}",
        published_at=published,
    )


def test_deduplicate_by_urn_handles_existing_db_and_intrabatch_duplicates() -> None:
    items = [
        _make_activity("urn:li:activity:1", "Valid detailed text with plenty of words about operations."),
        _make_activity("urn:li:activity:2", "Another valid detailed text with plenty of words here."),
        _make_activity("urn:li:activity:2", "Duplicate URN within the same scraped batch."),
    ]
    unique, dropped = deduplicate_by_urn(items, existing_urns={"urn:li:activity:1"})
    assert dropped == 2
    assert len(unique) == 1
    assert unique[0].urn == "urn:li:activity:2"


def test_short_and_boilerplate_comments_are_rejected() -> None:
    noisy, reason = is_boilerplate_or_short("Congrats on the new role!")
    assert noisy is True
    assert reason == "too_short"

    noisy_bp, reason_bp = is_boilerplate_or_short(
        "Great post, thanks so much for sharing these awesome insights with everyone today!"
    )
    assert noisy_bp is True
    assert reason_bp == "boilerplate"

    noisy_congrats, _ = is_boilerplate_or_short(
        "Huge congratulations on the launch team! Excited to see what you all build next!"
    )
    assert noisy_congrats is True

    clean, reason_ok = is_boilerplate_or_short(
        "Our finance team still spends five days every month manually matching freight invoices against POs in spreadsheets."
    )
    assert clean is False
    assert reason_ok == "ok"


def test_vendor_pitch_and_lead_magnet_posts_are_rejected() -> None:
    is_v1, _ = is_vendor_pitch_or_lead_magnet(
        "Still reconciling freight invoices in Excel? Comment 'PLAYBOOK' below and I'll send our free PDF!",
        "Founder at FreightBot AI",
    )
    assert is_v1 is True

    is_v2, _ = is_vendor_pitch_or_lead_magnet(
        "We help supply chain teams automate manual tracking. Book a free demo with our team this week.",
        "I help supply chain teams scale operations",
    )
    assert is_v2 is True

    is_buyer, _ = is_vendor_pitch_or_lead_magnet(
        "Our ops team is still stitching together four portals in spreadsheets and actively evaluating automation tools.",
        "VP of Supply Chain at Academy Sports",
    )
    assert is_buyer is False


def test_filter_activities_combines_dedup_recency_noise_and_vendors() -> None:
    items = [
        _make_activity(
            "urn:li:activity:already_seen",
            "We are actively evaluating automated AP reconciliation platforms this quarter.",
            days_ago=2,
        ),
        _make_activity(
            "urn:li:activity:stale_post",
            "Looking to replace our legacy warehouse spreadsheet tracking workflow soon.",
            days_ago=150,
        ),
        _make_activity(
            "urn:li:activity:short_noise",
            "Following for visibility!",
            days_ago=1,
        ),
        _make_activity(
            "urn:li:activity:vendor_spam",
            "Comment 'GUIDE' below and I'll send you our freight automation playbook or book a demo today!",
            days_ago=2,
            headline="I help supply chain teams automate freight invoices | Founder",
        ),
        _make_activity(
            "urn:li:activity:good_signal",
            "Manual handoffs between sales ops and fulfillment are breaking at 15k orders per month—building our vendor shortlist now.",
            days_ago=4,
        ),
    ]

    res = filter_activities(
        items,
        existing_urns={"urn:li:activity:already_seen"},
        max_age_days=90,
    )
    assert res.duplicates_dropped == 1
    assert res.stale_dropped == 1
    assert res.noise_dropped == 1
    assert res.vendors_dropped == 1
    assert len(res.passed_for_scoring) == 1
    assert res.passed_for_scoring[0].urn == "urn:li:activity:good_signal"
