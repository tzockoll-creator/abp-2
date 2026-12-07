"""Executive Triggers, News & Engineering Blogs Collector (Serper /news & /search)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Tuple

import httpx

from app.config import DEFAULT_MAX_AGE_DAYS, MAX_TARGET_ACCOUNTS, SAMPLE_FIXTURE_PATH, get_settings
from app.pipeline.apify_client import ProgressCallback, emit_progress
from app.schemas import RawSignalItem
from app.sources.serper_client import serper_query
from app.sources.utils import make_stable_urn, parse_iso_datetime

EXEC_TRIGGERS_CLAUSE = (
    '("CIO" OR "CTO" OR "CDO" OR "VP Engineering" OR "acquisition" OR "merger" '
    'OR "cloud partnership" OR "restructuring" OR "modernization")'
)
BLOG_HOSTS_CLAUSE = "(site:medium.com OR site:substack.com OR inurl:engineering OR inurl:techblog)"


def build_exec_news_query(account_name: str, pain_keywords: list[str]) -> str:
    clean_acct = account_name.replace('"', "").strip()
    extra = [k.replace('"', "").strip() for k in pain_keywords if k and k.strip()][:2]
    if extra:
        extra_or = " OR ".join(f'"{t}"' for t in extra)
        return f'"{clean_acct}" ({EXEC_TRIGGERS_CLAUSE[1:-1]} OR {extra_or})'
    return f'"{clean_acct}" {EXEC_TRIGGERS_CLAUSE}'


def build_engineering_blog_query(account_name: str, pain_keywords: list[str]) -> str:
    clean_acct = account_name.replace('"', "").strip()
    terms = [k.replace('"', "").strip() for k in pain_keywords if k and k.strip()][:4]
    if not terms:
        terms = ["AI", "architecture", "data", "modernization"]
    kw_clause = " OR ".join(f'"{t}"' for t in terms)
    return f'"{clean_acct}" {BLOG_HOSTS_CLAUSE} ({kw_clause})'


def load_mock_news_and_blog_signals(target_accounts: Optional[list[str]] = None) -> list[RawSignalItem]:
    raw = json.loads(SAMPLE_FIXTURE_PATH.read_text(encoding="utf-8"))
    scoped = [a.strip() for a in (target_accounts or []) if a and a.strip()]
    now = datetime.now(timezone.utc)
    items: list[RawSignalItem] = []

    for idx, entry in enumerate(raw.get("news_blogs", [])):
        acct = scoped[idx % len(scoped)] if scoped else str(entry.get("account") or raw.get("default_account") or "Northstar Freight")
        act_type = "blog" if entry.get("activity_type") == "blog" else "news"
        title = str(entry.get("title") or "Company Update").replace("{account}", acct)
        text = str(entry.get("text") or "").replace("{account}", acct)
        age_days = int(entry.get("age_days_ago", 10))
        url = str(entry.get("url") or f"https://news.example.com/{idx}")
        items.append(
            RawSignalItem(
                urn=entry.get("urn") or make_stable_urn(act_type, acct, url),
                source="news_blogs",
                scope="account",
                activity_type=act_type,
                target_account=acct,
                author_company=acct,
                title=title,
                text=text,
                post_url=url,
                published_at=(now - timedelta(days=age_days)).isoformat(),
                matched_query=str(entry.get("matched_query") or ""),
                metadata={"publisher": entry.get("publisher", "")},
            )
        )
    return items


async def collect_news_and_blog_signals(
    *,
    target_accounts: list[str],
    pain_keywords: list[str],
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    max_per_account: int = 3,
    mock: bool = True,
    progress_cb: Optional[ProgressCallback] = None,
) -> Tuple[list[RawSignalItem], dict[str, Any]]:
    """
    Pure async Executive News & Engineering Blog collector (MCP-ready).
    1. Queries Serper `/news` for executive appointments, M&A, cloud partnerships, restructuring.
    2. Queries Serper `/search` for engineering blog footprints (`medium.com`, `substack.com`,
       `inurl:engineering`, `inurl:techblog`).
    """
    if mock:
        items = load_mock_news_and_blog_signals(target_accounts)
        return items, {"serper_requests": 0}

    settings = get_settings()
    if not settings.has_serper_key:
        return [], {"serper_requests": 0, "skipped": "SERPER_API_KEY not configured"}

    accounts = [a.strip() for a in target_accounts if a and a.strip()][:MAX_TARGET_ACCOUNTS]
    if not accounts:
        return [], {"serper_requests": 0, "skipped": "No target accounts provided for News & Blogs"}

    await emit_progress(
        progress_cb,
        f"News & Blogs: scanning executive triggers & eng blogs for {len(accounts)} account(s)...",
    )

    sem = asyncio.Semaphore(4)
    serper_calls = 0

    async with httpx.AsyncClient(timeout=25.0) as client:
        async def _fetch_account(account: str) -> list[RawSignalItem]:
            nonlocal serper_calls
            news_q = build_exec_news_query(account, pain_keywords)
            blog_q = build_engineering_blog_query(account, pain_keywords)
            results: list[RawSignalItem] = []
            seen_urls: set[str] = set()

            async with sem:
                serper_calls += 1
                news_hits = await serper_query(
                    client,
                    settings.serper_api_key,
                    news_q,
                    endpoint="news",
                    num=max_per_account,
                    max_age_days=max_age_days,
                )
            for hit in news_hits[:max_per_account]:
                link = str(hit.get("link") or "").strip()
                title = str(hit.get("title") or "").strip()
                snippet = str(hit.get("snippet") or "").strip()
                if not link or link.lower() in seen_urls or not (title or snippet):
                    continue
                seen_urls.add(link.lower())
                pub_dt = parse_iso_datetime(hit.get("date"))
                publisher = str(hit.get("source") or "").strip()
                body = f"{title} ({publisher}) — {snippet}" if publisher else f"{title} — {snippet}"
                results.append(
                    RawSignalItem(
                        urn=make_stable_urn("news", account, link),
                        source="news_blogs",
                        scope="account",
                        activity_type="news",
                        target_account=account,
                        author_company=account,
                        title=title[:180],
                        text=body.strip(" —"),
                        post_url=link,
                        published_at=pub_dt.isoformat() if pub_dt else None,
                        matched_query=news_q,
                        metadata={"publisher": publisher},
                    )
                )

            async with sem:
                serper_calls += 1
                blog_hits = await serper_query(
                    client,
                    settings.serper_api_key,
                    blog_q,
                    endpoint="search",
                    num=max_per_account,
                    max_age_days=max_age_days,
                )
            for hit in blog_hits[:max_per_account]:
                link = str(hit.get("link") or "").strip()
                title = str(hit.get("title") or "").strip()
                snippet = str(hit.get("snippet") or "").strip()
                if not link or link.lower() in seen_urls or not (title or snippet):
                    continue
                seen_urls.add(link.lower())
                pub_dt = parse_iso_datetime(hit.get("date"))
                body = f"{title} — {snippet}".strip(" —")
                results.append(
                    RawSignalItem(
                        urn=make_stable_urn("blog", account, link),
                        source="news_blogs",
                        scope="account",
                        activity_type="blog",
                        target_account=account,
                        author_company=account,
                        title=title[:180],
                        text=body,
                        post_url=link,
                        published_at=pub_dt.isoformat() if pub_dt else None,
                        matched_query=blog_q,
                    )
                )

            return results

        per_account = await asyncio.gather(*(_fetch_account(a) for a in accounts), return_exceptions=True)

    collected: list[RawSignalItem] = []
    errors: list[str] = []
    for res in per_account:
        if isinstance(res, Exception):
            errors.append(str(res))
        else:
            collected.extend(res)

    telemetry: dict[str, Any] = {"serper_requests": serper_calls}
    if errors and not collected:
        raise RuntimeError(errors[0])
    if errors:
        telemetry["warnings"] = errors[:3]
    return collected, telemetry
