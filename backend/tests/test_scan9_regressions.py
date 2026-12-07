"""Regression suite built from exact Scan 9 precision failures."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.pipeline import classifier
from app.pipeline.classifier import classify_activities, sanitize_outreach_draft
from app.pipeline.filter import filter_activities
from app.schemas import BatchItemEvaluation, BatchSignalEvaluation, RawSignalItem


def _recent_iso(days_ago: int = 3) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


def test_scan9_blank_company_and_off_target_commenters_dropped_before_llm() -> None:
    """
    Blank contact_company and off-target commenters (e.g., Charles Schwab / IBM on an
    AT&T post) MUST be dropped deterministically before any Gemini call.
    """
    target_accounts = ["AT&T", "Academy Sports + Outdoors", "Alkami Technology"]
    items = [
        # Blank company + generic headline without target account -> MUST DROP
        RawSignalItem(
            urn="urn:li:post:blank_co",
            source="linkedin",
            scope="person",
            activity_type="post",
            contact_name="Alex Mercer",
            contact_title="Lead Engineer",
            author_headline="Lead Engineer | Generative AI x Enterprise Product Engineering",
            author_company="",
            linkedin_url="https://www.linkedin.com/in/alex-mercer-eng",
            text="We are actively evaluating AI-native custom app platforms to replace legacy SaaS connectors.",
            post_url="https://www.linkedin.com/posts/alex-mercer-eng_1",
            published_at=_recent_iso(),
        ),
        # Off-target commenter (Charles Schwab on an AT&T post) -> MUST DROP
        RawSignalItem(
            urn="urn:li:comment:schwab_on_att",
            source="linkedin",
            scope="person",
            activity_type="comment",
            contact_name="Jordan Blake",
            contact_title="VP of Engineering",
            author_headline="VP of Engineering at Charles Schwab",
            author_company="Charles Schwab",
            linkedin_url="https://www.linkedin.com/in/jordan-schwab",
            text="Living this exact legacy modernization nightmare right now—evaluating platforms this quarter.",
            parent_post_text="AT&T engineering post on enterprise modernization.",
            post_url="https://www.linkedin.com/feed/update/urn:li:activity:att1",
            published_at=_recent_iso(),
        ),
        # Off-target commenter (IBM on an AT&T post) -> MUST DROP
        RawSignalItem(
            urn="urn:li:comment:ibm_on_att",
            source="linkedin",
            scope="person",
            activity_type="comment",
            contact_name="Alex Consultant",
            contact_title="Principal Architect",
            author_headline="Principal Architect at IBM",
            author_company="IBM",
            linkedin_url="https://www.linkedin.com/in/alex-ibm",
            text="Enterprise AI modernization requires ripping out legacy connectors and manual workflows.",
            parent_post_text="AT&T engineering post on enterprise modernization.",
            post_url="https://www.linkedin.com/feed/update/urn:li:activity:att2",
            published_at=_recent_iso(),
        ),
        # Valid target-account buyer (alias 'Alkami' -> 'Alkami Technology') -> MUST PASS
        RawSignalItem(
            urn="urn:li:post:valid_alkami",
            source="linkedin",
            scope="person",
            activity_type="post",
            contact_name="Priya Nair",
            contact_title="VP of Engineering",
            author_headline="VP of Engineering at Alkami",
            author_company="Alkami",
            linkedin_url="https://www.linkedin.com/in/priya-nair-eng",
            text="Moving to an AI-native SDLC is accelerating our cloud modernization, though upstream requirements remain a bottleneck.",
            post_url="https://www.linkedin.com/posts/priya-nair-eng_1",
            published_at=_recent_iso(),
        ),
    ]

    res = filter_activities(items, target_accounts=target_accounts)
    assert res.off_target_dropped == 3
    assert [i.urn for i in res.passed_for_scoring] == ["urn:li:post:valid_alkami"]
    assert res.passed_for_scoring[0].target_account == "Alkami Technology"


def test_scan9_sales_rep_titles_dropped_by_negative_persona_filter() -> None:
    """
    Sales rep titles (e.g., 'Area Sales Director', 'Director - In Home Sales',
    'Account Executive') MUST be dropped deterministically before Gemini.
    """
    target_accounts = ["E2open", "AT&T"]
    items = [
        RawSignalItem(
            urn="urn:li:post:area_sales_director",
            source="linkedin",
            scope="person",
            activity_type="post",
            contact_name="Grant Keller",
            contact_title="Area Sales Director",
            author_headline="Area Sales Director at e2open",
            author_company="e2open",
            linkedin_url="https://www.linkedin.com/in/grant-keller-sales",
            text="In the UK, open banking quietly changed legacy integration architecture across enterprise platforms.",
            post_url="https://www.linkedin.com/posts/grant-keller_1",
            published_at=_recent_iso(),
        ),
        RawSignalItem(
            urn="urn:li:post:in_home_sales",
            source="linkedin",
            scope="person",
            activity_type="post",
            contact_name="Devon Brooks",
            contact_title="Director - In Home Sales",
            author_headline="Director - In Home Sales at AT&T",
            author_company="AT&T",
            linkedin_url="https://www.linkedin.com/in/devon-brooks-sales",
            text="Looking into new tools for our sales team—probably the best tool in my tool belt for field workflows.",
            post_url="https://www.linkedin.com/posts/devon-brooks_1",
            published_at=_recent_iso(),
        ),
        RawSignalItem(
            urn="urn:li:post:valid_cio",
            source="linkedin",
            scope="person",
            activity_type="post",
            contact_name="VP Platform",
            contact_title="VP of Enterprise Architecture",
            author_headline="VP of Enterprise Architecture at AT&T",
            author_company="AT&T",
            linkedin_url="https://www.linkedin.com/in/vp-arch-att",
            text="We are actively evaluating ways to remove brittle middleware and legacy data connectors across systems.",
            post_url="https://www.linkedin.com/posts/vp-arch_1",
            published_at=_recent_iso(),
        ),
    ]

    res = filter_activities(
        items,
        target_accounts=target_accounts,
        ideal_personas=["Chief Information Officer", "VP of Enterprise Architecture"],
    )
    assert res.persona_dropped == 2
    assert [i.urn for i in res.passed_for_scoring] == ["urn:li:post:valid_cio"]


@pytest.mark.asyncio
async def test_scan9_throwaway_comment_on_high_signal_parent_post_scores_not_relevant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Throwaway comment ('Unfortunately, I will miss it due to a business trip.') on a
    high-signal parent post MUST be dropped by filter AND score is_relevant=False
    even if passed straight into classify_activities().
    """
    throwaway = RawSignalItem(
        urn="urn:li:comment:business_trip",
        source="linkedin",
        scope="person",
        activity_type="comment",
        target_account="AT&T",
        contact_name="Casey Lin",
        contact_title="Director - Architecture",
        author_headline="Director - Architecture at AT&T",
        author_company="AT&T",
        linkedin_url="https://www.linkedin.com/in/casey-lin-arch",
        text="Nice. Unfortunately, I will miss it due to a business trip. Have a great speech!",
        parent_post_text=(
            "Excited to share how we are ripping out legacy ERP connectors and actively "
            "evaluating AI-native enterprise app platforms this quarter!"
        ),
        post_url="https://www.linkedin.com/feed/update/urn:li:activity:9999",
        published_at=_recent_iso(),
    )

    # 1. Deterministic filter catches it before Gemini
    filt = filter_activities([throwaway], target_accounts=["AT&T"])
    assert filt.noise_dropped == 1
    assert filt.passed_for_scoring == []

    # 2. Defensive classifier guard forces is_relevant=False even if LLM mistakenly scores it high
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    def fake_llm_hallucinating_parent_score(*args, **kwargs) -> BatchSignalEvaluation:
        return BatchSignalEvaluation(
            evaluations=[
                BatchItemEvaluation(
                    activity_urn=throwaway.urn,
                    is_relevant=True,
                    confidence=0.85,
                    signal_type="Active Evaluation",
                    reasoning="Parent post mentions ERP modernization.",
                    evidence_quote=throwaway.text,
                    suggested_angle="Loved your post on ERP modernization!",
                    linkedin_note="Hope this finds you well — loved your post!",
                    author_role_fit="Champion",
                    inferred_title="Director - Architecture",
                    inferred_company="AT&T",
                )
            ]
        )

    monkeypatch.setattr(classifier, "_score_batch_gemini_sync", fake_llm_hallucinating_parent_score)
    scored, _ = await classify_activities(
        [throwaway],
        account_name="AT&T",
        pitch_or_pain="AI-native custom enterprise apps",
        pain_indicators=["legacy ERP modernization"],
        allow_mock_fallback=False,
    )
    assert len(scored) == 1
    assert scored[0]["is_relevant"] is False
    assert scored[0]["confidence"] <= 0.15


def test_scan9_comment_outreach_draft_never_says_loved_your_post_or_cliches() -> None:
    """
    Comment outreach drafts MUST NOT say 'loved your post' / 'your post' or contain
    banned SDR cliches.
    """
    raw_draft = (
        "Hope this finds you well! Loved your post on integration middleware — "
        "it really resonated with our team. Our game-changer platform can supercharge "
        "and revolutionize your workflow to unlock ROI. Reaching out because I'd love "
        "a quick 15-minute call about your recent LinkedIn post."
    )
    sanitized = sanitize_outreach_draft(raw_draft, activity_type="comment", scope="person")
    lower = sanitized.lower()

    assert "loved your post" not in lower
    assert "your post" not in lower
    assert "your recent linkedin post" not in lower
    assert "hope this finds you well" not in lower
    assert "resonated with" not in lower
    assert "game-changer" not in lower
    assert "supercharge" not in lower
    assert "revolutionize" not in lower
    assert "unlock" not in lower
    assert "reaching out because" not in lower
    assert "quick 15-minute call" not in lower
    assert "your comment" in lower
