"""LinkedIn Pain-First Post & Comment Collector via Apify HarvestAPI (no cookies)."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Tuple

import httpx

from app.config import (
    APIFY_MAX_COMPANIES_PER_RUN,
    APIFY_MAX_WAIT_SECONDS,
    APIFY_POST_SEARCH_ACTOR,
    DEFAULT_MAX_AGE_DAYS,
    DEFAULT_MAX_COMMENTS_PER_POST,
    DEFAULT_MAX_POSTS_PER_QUERY,
    MAX_TARGET_ACCOUNTS,
    SAMPLE_FIXTURE_PATH,
    get_settings,
)
from app.pipeline.apify_client import (
    APIFY_HTTP_LIMITS,
    CancelCheckCallback,
    ProgressCallback,
    ProviderRunCallback,
    emit_progress,
    run_apify_actor_async,
)
from app.schemas import RawSignalItem
from app.sources.utils import (
    canonicalize_linkedin_url,
    extract_title_company_hint,
    parse_iso_datetime,
)


def map_age_days_to_posted_limit(max_age_days: int) -> str:
    """Maps `max_age_days` onto `harvestapi~linkedin-post-search`'s `postedLimit` enum."""
    if max_age_days <= 1:
        return "24h"
    if max_age_days <= 7:
        return "week"
    if max_age_days <= 31:
        return "month"
    if max_age_days <= 95:
        return "3months"
    if max_age_days <= 185:
        return "6months"
    return "year"


def build_post_search_payload(
    search_queries: list[str],
    *,
    target_accounts: Optional[list[str]] = None,
    max_posts_per_query: int = DEFAULT_MAX_POSTS_PER_QUERY,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    include_comments: bool = True,
    max_comments_per_post: int = DEFAULT_MAX_COMMENTS_PER_POST,
    sort_by: str = "relevance",
) -> dict[str, Any]:
    """
    Builds the exact input payload for `harvestapi~linkedin-post-search` (no cookies).
    """
    cleaned_queries = [q.strip() for q in search_queries if q and q.strip()][:5]
    if not cleaned_queries:
        raise ValueError("At least one search query is required for LinkedIn post search.")

    posted_limit = map_age_days_to_posted_limit(max_age_days)
    capped_posts = max(1, min(50, int(max_posts_per_query)))
    payload: dict[str, Any] = {
        "searchQueries": cleaned_queries,
        "maxPosts": capped_posts,
        "scrapePages": 3 if capped_posts <= 25 else 5,
        "postedLimit": posted_limit,
        "sortBy": sort_by if sort_by in ("relevance", "date") else "relevance",
        "profileScraperMode": "short",
        "scrapeComments": bool(include_comments),
        "postNestedComments": False,
    }
    if include_comments:
        payload["maxComments"] = max(1, min(30, int(max_comments_per_post)))
        payload["commentsPostedLimit"] = posted_limit
        payload["commentsProfileScraperMode"] = "short"

    cleaned_accounts = [
        re.sub(r"\s*,\s*", " ", a.strip())
        for a in (target_accounts or [])
        if a and a.strip()
    ]
    if cleaned_accounts:
        payload["authorsCompanies"] = cleaned_accounts[:APIFY_MAX_COMPANIES_PER_RUN]

    return payload


def chunk_target_accounts(
    target_accounts: Optional[list[str]],
    chunk_size: int = APIFY_MAX_COMPANIES_PER_RUN,
) -> list[list[str]]:
    """Splits `target_accounts` into batches of <= `chunk_size` (returns `[[]]` for Market-Wide)."""
    cleaned = [a.strip() for a in (target_accounts or []) if a and a.strip()][:MAX_TARGET_ACCOUNTS]
    if not cleaned:
        return [[]]
    size = max(1, chunk_size)
    return [cleaned[i : i + size] for i in range(0, len(cleaned), size)]


def _extract_author_info(item: dict[str, Any]) -> Optional[Tuple[str, str, str, str]]:
    author = item.get("author") or item.get("actor") or item.get("commenter") or {}
    if not isinstance(author, dict):
        author = {}

    if str(author.get("type") or "").strip().lower() == "company":
        return None

    url_candidates = [
        author.get("linkedinUrl"),
        author.get("profileUrl"),
        author.get("url"),
        f"https://www.linkedin.com/in/{author['publicIdentifier']}"
        if author.get("publicIdentifier")
        else None,
        f"https://www.linkedin.com/in/{author['username']}" if author.get("username") else None,
        item.get("authorUrl"),
        item.get("profileUrl"),
    ]
    canon_url: Optional[str] = None
    for cand in url_candidates:
        if isinstance(cand, str) and cand.strip():
            canon = canonicalize_linkedin_url(cand)
            if canon:
                canon_url = canon
                break
    if not canon_url:
        return None

    first = str(author.get("firstName") or "").strip()
    last = str(author.get("lastName") or "").strip()
    name = (
        str(author.get("name") or author.get("fullName") or "").strip()
        or f"{first} {last}".strip()
        or "LinkedIn Member"
    )
    headline = str(
        author.get("info")
        or author.get("headline")
        or author.get("position")
        or author.get("occupation")
        or item.get("authorHeadline")
        or ""
    ).strip()
    company = str(author.get("companyName") or author.get("company") or "").strip()
    return name, headline, canon_url, company


def _extract_post_keys(item: dict[str, Any]) -> list[str]:
    keys: list[str] = []
    for k in ("id", "urn", "entityId", "postId", "shareUrn", "linkedinUrl", "url", "postUrl"):
        val = item.get(k)
        if isinstance(val, str) and val.strip():
            keys.append(val.strip())
    return keys


def _is_comment_item(item: dict[str, Any]) -> bool:
    item_type = str(item.get("type") or "").strip().lower()
    if item_type == "comment":
        return True
    if item.get("commentUrn") or item.get("commentary"):
        if not item.get("content") and not item.get("postContent"):
            return True
    if item.get("postId") and item_type != "post":
        return True
    return False


def _extract_iso_published(item: dict[str, Any]) -> Optional[str]:
    for key in (
        "postedAt",
        "postedAtIso",
        "createdAt",
        "createdAtIso",
        "createdAtTimestamp",
        "publishedAt",
        "timestamp",
    ):
        dt = parse_iso_datetime(item.get(key))
        if dt:
            return dt.isoformat()
    return None


def _build_comment_activity(
    comment: dict[str, Any],
    *,
    parent_text: Optional[str],
    parent_url: str,
    idx: int,
    matched_query: str = "",
) -> Optional[RawSignalItem]:
    author_info = _extract_author_info(comment)
    if not author_info:
        return None
    name, headline, canon_url, raw_company = author_info

    text = str(comment.get("commentary") or comment.get("text") or comment.get("content") or "").strip()
    if not text:
        return None

    urn = str(
        comment.get("urn")
        or comment.get("commentUrn")
        or comment.get("id")
        or f"urn:li:comment:search:{abs(hash((canon_url, text[:80], idx)))}"
    ).strip()
    post_url = str(
        comment.get("linkedinUrl")
        or comment.get("commentUrl")
        or comment.get("postUrl")
        or parent_url
        or canon_url
    ).strip()
    title_hint, company_hint = extract_title_company_hint(headline)
    company = raw_company or company_hint

    return RawSignalItem(
        urn=urn,
        source="linkedin",
        scope="person",
        activity_type="comment",
        target_account=company,
        contact_name=name,
        contact_title=title_hint,
        author_headline=headline,
        author_company=company,
        linkedin_url=canon_url,
        text=text,
        parent_post_text=parent_text,
        post_url=post_url,
        published_at=_extract_iso_published(comment),
        matched_query=matched_query,
    )


def parse_post_search_results(
    items: list[dict[str, Any]],
) -> Tuple[list[RawSignalItem], int, int]:
    """
    Normalizes raw items returned by `harvestapi~linkedin-post-search` into unified
    `RawSignalItem` objects covering posts and scraped comments.
    """
    post_index: dict[str, Tuple[str, str]] = {}
    post_items: list[dict[str, Any]] = []
    comment_items: list[dict[str, Any]] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        if _is_comment_item(item):
            comment_items.append(item)
        else:
            post_items.append(item)
            p_text = str(item.get("content") or item.get("text") or "").strip()
            p_url = str(item.get("linkedinUrl") or item.get("url") or "").strip()
            if p_text or p_url:
                for key in _extract_post_keys(item):
                    post_index[key] = (p_text, p_url)

    activities: list[RawSignalItem] = []
    posts_count = 0
    comments_count = 0

    for idx, item in enumerate(post_items):
        text = str(item.get("content") or item.get("text") or "").strip()
        post_url = str(item.get("linkedinUrl") or item.get("url") or "").strip()
        query_meta = str(
            (item.get("query") or {}).get("search")
            if isinstance(item.get("query"), dict)
            else item.get("searchQuery") or ""
        ).strip()

        author_info = _extract_author_info(item)
        if author_info and text:
            name, headline, canon_url, raw_company = author_info
            urn = str(
                item.get("urn")
                or item.get("id")
                or item.get("entityId")
                or f"urn:li:post:search:{abs(hash((canon_url, text[:80], idx)))}"
            ).strip()
            title_hint, company_hint = extract_title_company_hint(headline)
            company = raw_company or company_hint
            activities.append(
                RawSignalItem(
                    urn=urn,
                    source="linkedin",
                    scope="person",
                    activity_type="post",
                    target_account=company,
                    contact_name=name,
                    contact_title=title_hint,
                    author_headline=headline,
                    author_company=company,
                    linkedin_url=canon_url,
                    text=text,
                    parent_post_text=None,
                    post_url=post_url or canon_url,
                    published_at=_extract_iso_published(item),
                    matched_query=query_meta,
                )
            )
            posts_count += 1

        nested_comments = item.get("comments")
        if isinstance(nested_comments, list):
            for c_idx, comment in enumerate(nested_comments):
                if not isinstance(comment, dict):
                    continue
                act = _build_comment_activity(
                    comment,
                    parent_text=text or None,
                    parent_url=post_url,
                    idx=idx * 100 + c_idx,
                    matched_query=query_meta,
                )
                if act:
                    activities.append(act)
                    comments_count += 1

    for idx, comment in enumerate(comment_items):
        parent_text: Optional[str] = None
        parent_url = ""
        for ref_key in ("postId", "postUrn", "parentPostId", "postUrl"):
            ref_val = comment.get(ref_key)
            if isinstance(ref_val, str) and ref_val.strip() in post_index:
                parent_text, parent_url = post_index[ref_val.strip()]
                break
        if not parent_text and isinstance(comment.get("post"), dict):
            parent_text = str(
                comment["post"].get("content") or comment["post"].get("text") or ""
            ).strip() or None
            parent_url = str(
                comment["post"].get("linkedinUrl") or comment["post"].get("url") or parent_url
            ).strip()

        query_meta = str(comment.get("searchQuery") or "").strip()
        act = _build_comment_activity(
            comment,
            parent_text=parent_text,
            parent_url=parent_url,
            idx=idx,
            matched_query=query_meta,
        )
        if act:
            activities.append(act)
            comments_count += 1

    return activities, posts_count, comments_count


def load_mock_linkedin_signals(
    *,
    target_accounts: Optional[list[str]] = None,
    include_comments: bool = True,
) -> Tuple[list[RawSignalItem], int, int]:
    """Loads realistic pain-matched LinkedIn posts & comments from sample_run.json."""
    raw = json.loads(SAMPLE_FIXTURE_PATH.read_text(encoding="utf-8"))
    contacts_by_key = {c["key"]: c for c in raw.get("contacts", [])}
    now = datetime.now(timezone.utc)
    scoped_accounts = [a.strip() for a in (target_accounts or []) if a and a.strip()]

    activities: list[RawSignalItem] = []
    posts_count = 0
    comments_count = 0
    buyer_account_idx = 0

    for item in raw.get("activities", []):
        act_type = item.get("activity_type", "post")
        if act_type == "comment" and not include_comments:
            continue

        contact = contacts_by_key.get(item.get("contact_key"), {})
        keep_literal_company = bool(
            contact.get("is_vendor") or contact.get("is_off_target")
        )
        company = str(contact.get("company") or "")
        if not keep_literal_company:
            if scoped_accounts:
                company = scoped_accounts[buyer_account_idx % len(scoped_accounts)]
                buyer_account_idx += 1
            elif not company:
                company = str(raw.get("default_account") or "Northstar Freight")

        title = str(contact.get("title") or "Executive")
        headline = str(contact.get("headline") or (f"{title} at {company}" if company else title))
        if scoped_accounts and not keep_literal_company and contact.get("company"):
            headline = headline.replace(str(contact["company"]), company)

        age_days = int(item.get("age_days_ago", 3))
        published_iso = (now - timedelta(days=age_days)).isoformat()
        canon_url = (
            canonicalize_linkedin_url(str(contact.get("linkedin_url") or ""))
            or str(contact.get("linkedin_url") or "https://www.linkedin.com/in/mock-member")
        )

        activities.append(
            RawSignalItem(
                urn=item["urn"],
                source="linkedin",
                scope="person",
                activity_type=act_type,
                target_account=company,
                contact_name=str(contact.get("name") or "LinkedIn Member"),
                contact_title=title,
                author_headline=headline,
                author_company=company,
                author_location=str(contact.get("location") or ""),
                linkedin_url=canon_url,
                text=item["text"],
                parent_post_text=item.get("parent_post_text"),
                post_url=item["post_url"],
                published_at=published_iso,
                matched_query=str(item.get("matched_query") or ""),
            )
        )
        if act_type == "comment":
            comments_count += 1
        else:
            posts_count += 1

    return activities, posts_count, comments_count


async def _run_apify_post_search(
    token: str,
    payload: dict[str, Any],
    *,
    label: str = "post search",
    progress_cb: Optional[ProgressCallback] = None,
    max_wait_seconds: float = APIFY_MAX_WAIT_SECONDS,
    existing_run_id: Optional[str] = None,
    existing_dataset_id: Optional[str] = None,
    on_run_started: Optional[ProviderRunCallback] = None,
    cancel_check: Optional[CancelCheckCallback] = None,
) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=60.0, limits=APIFY_HTTP_LIMITS) as client:
        return await run_apify_actor_async(
            client,
            token,
            APIFY_POST_SEARCH_ACTOR,
            payload,
            label=label,
            progress_cb=progress_cb,
            max_wait_seconds=max_wait_seconds,
            existing_run_id=existing_run_id,
            existing_dataset_id=existing_dataset_id,
            on_run_started=on_run_started,
            cancel_check=cancel_check,
        )


async def collect_linkedin_signals(
    *,
    search_queries: list[str],
    target_accounts: Optional[list[str]] = None,
    max_posts_per_query: int = DEFAULT_MAX_POSTS_PER_QUERY,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    include_comments: bool = True,
    max_comments_per_post: int = DEFAULT_MAX_COMMENTS_PER_POST,
    mock: bool = True,
    progress_cb: Optional[ProgressCallback] = None,
    existing_provider_runs: Optional[dict[str, Any]] = None,
    on_provider_run: Optional[Any] = None,
    cancel_check: Optional[CancelCheckCallback] = None,
) -> Tuple[list[RawSignalItem], dict[str, Any]]:
    """
    Pure async LinkedIn collector (MCP-ready).
    Returns (items, telemetry) where telemetry contains posts_count, comments_count, apify_actor_runs.
    Supports crash/restart recovery via `existing_provider_runs` so already-started Apify runs
    are resumed instead of creating duplicate paid actor jobs.
    """
    if mock:
        acts, posts_count, comments_count = load_mock_linkedin_signals(
            target_accounts=target_accounts,
            include_comments=include_comments,
        )
        return acts, {
            "posts_scraped": posts_count,
            "comments_scraped": comments_count,
            "apify_actor_runs": 0,
        }

    settings = get_settings()
    if not settings.has_apify_token:
        raise RuntimeError("APIFY_API_TOKEN is required for live LinkedIn post search.")

    batches = chunk_target_accounts(target_accounts, chunk_size=APIFY_MAX_COMPANIES_PER_RUN)
    total_accounts = sum(len(b) for b in batches)
    scope_desc = (
        f"{total_accounts} target account(s) across {len(batches)} batch(es)"
        if total_accounts
        else "market-wide LinkedIn"
    )
    await emit_progress(
        progress_cb,
        f"LinkedIn: searching {scope_desc} with {len(search_queries)} pain queries...",
    )

    prior_runs = existing_provider_runs or {}
    new_runs_started = 0

    async def _run_batch(batch_idx: int, batch_accounts: list[str]) -> list[dict[str, Any]]:
        nonlocal new_runs_started
        payload = build_post_search_payload(
            search_queries,
            target_accounts=batch_accounts or None,
            max_posts_per_query=max_posts_per_query,
            max_age_days=max_age_days,
            include_comments=include_comments,
            max_comments_per_post=max_comments_per_post,
        )
        batch_label = (
            f"LinkedIn (batch {batch_idx + 1}/{len(batches)})"
            if len(batches) > 1
            else "LinkedIn"
        )
        run_key = f"linkedin:batch:{batch_idx}"
        prior = prior_runs.get(run_key) if isinstance(prior_runs.get(run_key), dict) else None
        existing_run_id = None
        existing_dataset_id = None
        if prior and prior.get("run_id") and prior.get("status") not in ("FAILED", "ABORTED", "TIMED-OUT"):
            existing_run_id = str(prior["run_id"])
            existing_dataset_id = str(prior["dataset_id"]) if prior.get("dataset_id") else None
        else:
            new_runs_started += 1

        def _record_run(info: dict[str, Any]) -> None:
            if on_provider_run:
                on_provider_run(run_key, info)

        return await _run_apify_post_search(
            settings.apify_api_token,
            payload,
            label=batch_label,
            progress_cb=progress_cb,
            existing_run_id=existing_run_id,
            existing_dataset_id=existing_dataset_id,
            on_run_started=_record_run if on_provider_run else None,
            cancel_check=cancel_check,
        )

    batch_results = await asyncio.gather(
        *(_run_batch(idx, batch) for idx, batch in enumerate(batches))
    )
    all_raw_items: list[dict[str, Any]] = []
    for raw_items in batch_results:
        all_raw_items.extend(raw_items)

    activities, posts_count, comments_count = parse_post_search_results(all_raw_items)
    return activities, {
        "posts_scraped": posts_count,
        "comments_scraped": comments_count,
        "apify_actor_runs": new_runs_started,
    }
