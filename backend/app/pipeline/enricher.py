"""Stage 5 (Optional): Enrich High-Confidence Signal Winners via Apify Profile Scraper."""

from __future__ import annotations

from typing import Any, Optional, Tuple

import httpx

from app.config import (
    APIFY_MAX_WAIT_SECONDS,
    APIFY_PROFILE_SCRAPER_ACTOR,
    MAX_ENRICH_WINNERS,
    get_settings,
)
from app.pipeline.apify_client import (
    APIFY_HTTP_LIMITS,
    ProgressCallback,
    emit_progress,
    run_apify_actor_async,
)
from app.sources.utils import canonicalize_linkedin_url

PROFILE_SCRAPER_MODE_NO_EMAIL = "Profile details no email ($4 per 1k)"


def _extract_profile_enrichment(item: dict[str, Any]) -> Optional[Tuple[str, dict[str, Any]]]:
    """
    Parses a single profile record returned by `harvestapi~linkedin-profile-scraper`
    into (canonical_url, {title, company, location, snippet}).
    """
    canon_url: Optional[str] = None
    pub_id = str(item.get("publicIdentifier") or "").strip().strip("/")
    if pub_id:
        canon_url = canonicalize_linkedin_url(f"https://www.linkedin.com/in/{pub_id}")
    if not canon_url:
        for key in ("linkedinUrl", "profileUrl", "url"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                canon_url = canonicalize_linkedin_url(val)
                if canon_url:
                    break
    if not canon_url:
        return None

    title = ""
    company = ""

    for list_key in ("currentPosition", "currentPositions"):
        positions = item.get(list_key)
        if isinstance(positions, list) and positions:
            first = positions[0]
            if isinstance(first, dict):
                company = str(first.get("companyName") or company).strip()
                title = str(first.get("title") or first.get("position") or title).strip()
                if title or company:
                    break

    if not title or not company:
        experience = item.get("experience")
        if isinstance(experience, list):
            for exp in experience:
                if not isinstance(exp, dict):
                    continue
                is_current = exp.get("current") is True or exp.get("endDate") in (None, "", "Present")
                if not is_current:
                    continue
                title = title or str(exp.get("position") or exp.get("title") or "").strip()
                company = company or str(exp.get("companyName") or "").strip()
                if title and company:
                    break

    headline = str(item.get("headline") or "").strip()
    if not title and headline:
        title = headline[:120]

    location_obj = item.get("location")
    location = ""
    if isinstance(location_obj, dict):
        location = str(
            location_obj.get("linkedinText")
            or (location_obj.get("parsed") or {}).get("text")
            or ""
        ).strip()
    elif isinstance(location_obj, str):
        location = location_obj.strip()

    snippet = headline or (f"{title} at {company}" if title and company else title)
    if location and snippet and location not in snippet:
        snippet = f"{snippet} · {location}"

    return canon_url, {
        "title": title[:160] if title else None,
        "company": company[:160] if company else None,
        "location": location[:160] if location else None,
        "snippet": snippet[:280] if snippet else None,
    }


async def _run_apify_profile_scraper(
    token: str,
    urls: list[str],
    *,
    progress_cb: Optional[ProgressCallback] = None,
    max_wait_seconds: float = APIFY_MAX_WAIT_SECONDS,
) -> list[dict[str, Any]]:
    payload = {
        "profileScraperMode": PROFILE_SCRAPER_MODE_NO_EMAIL,
        "urls": urls,
    }
    async with httpx.AsyncClient(timeout=60.0, limits=APIFY_HTTP_LIMITS) as client:
        return await run_apify_actor_async(
            client,
            token,
            APIFY_PROFILE_SCRAPER_ACTOR,
            payload,
            label="winner profile enrichment",
            progress_cb=progress_cb,
            max_wait_seconds=max_wait_seconds,
        )


async def enrich_winner_profiles(
    winner_contacts: list[dict[str, Any]],
    *,
    mock: bool = True,
    max_profiles: int = MAX_ENRICH_WINNERS,
    progress_cb: Optional[ProgressCallback] = None,
) -> Tuple[dict[str, dict[str, Any]], int]:
    """
    Enriches up to `max_profiles` high-confidence signal winners with verified
    current title, current company, and geographic location.
    Returns (enrichment_by_lower_url, apify_actor_runs).
    """
    unique_urls: list[str] = []
    seen: set[str] = set()
    by_lower: dict[str, dict[str, Any]] = {}

    for contact in winner_contacts:
        canon = canonicalize_linkedin_url(str(contact.get("linkedin_url") or ""))
        if not canon:
            continue
        key = canon.lower()
        if key in seen:
            continue
        seen.add(key)
        unique_urls.append(canon)
        by_lower[key] = contact
        if len(unique_urls) >= max_profiles:
            break

    if not unique_urls:
        return {}, 0

    if mock:
        enriched: dict[str, dict[str, Any]] = {}
        for key, contact in by_lower.items():
            loc = contact.get("location") or "Houston, Texas, United States"
            enriched[key] = {
                "title": contact.get("title"),
                "company": contact.get("company"),
                "location": loc,
                "snippet": contact.get("snippet") or f"{contact.get('title', '')} · {loc}".strip(" ·"),
            }
        return enriched, 0

    settings = get_settings()
    if not settings.has_apify_token:
        raise RuntimeError("APIFY_API_TOKEN is required for live winner profile enrichment.")

    await emit_progress(
        progress_cb,
        f"Enriching {len(unique_urls)} high-intent winner profile(s) via Apify...",
    )
    raw_profiles = await _run_apify_profile_scraper(
        settings.apify_api_token,
        unique_urls,
        progress_cb=progress_cb,
    )
    enriched = {}
    for item in raw_profiles:
        if not isinstance(item, dict):
            continue
        parsed = _extract_profile_enrichment(item)
        if parsed:
            canon_url, fields = parsed
            enriched[canon_url.lower()] = fields
    return enriched, 1
