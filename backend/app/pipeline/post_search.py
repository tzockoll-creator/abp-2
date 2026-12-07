"""Backward-compatible re-export shim for LinkedIn post search collector (`app.sources.linkedin`)."""

from __future__ import annotations

from app.sources.linkedin import (
    _run_apify_post_search,
    build_post_search_payload,
    chunk_target_accounts,
    collect_linkedin_signals,
    load_mock_linkedin_signals,
    map_age_days_to_posted_limit,
    parse_post_search_results,
)
from app.sources.utils import (
    canonicalize_linkedin_url,
    extract_title_company_hint,
    parse_iso_datetime,
)

load_mock_post_search_activities = load_mock_linkedin_signals
search_pain_activities = collect_linkedin_signals

__all__ = [
    "_run_apify_post_search",
    "build_post_search_payload",
    "canonicalize_linkedin_url",
    "chunk_target_accounts",
    "collect_linkedin_signals",
    "extract_title_company_hint",
    "load_mock_linkedin_signals",
    "load_mock_post_search_activities",
    "map_age_days_to_posted_limit",
    "parse_iso_datetime",
    "parse_post_search_results",
    "search_pain_activities",
]
