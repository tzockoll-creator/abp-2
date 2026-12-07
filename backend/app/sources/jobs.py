"""ATS Job Postings Collector (Serper /search) — account-scoped funded-pain triggers."""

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

ATS_HOSTS_CLAUSE = "(site:myworkdayjobs.com OR site:greenhouse.io OR site:lever.co OR site:icims.com)"


def build_ats_job_query(account_name: str, pain_keywords: list[str]) -> str:
    clean_acct = account_name.replace('"', "").strip()
    terms = [k.replace('"', "").strip() for k in pain_keywords if k and k.strip()][:5]
    if not terms:
        terms = ["AI", "modernization", "data platform", "integration"]
    kw_clause = " OR ".join(f'"{t}"' for t in terms)
    return f'{ATS_HOSTS_CLAUSE} "{clean_acct}" ({kw_clause})'


def load_mock_job_signals(target_accounts: Optional[list[str]] = None) -> list[RawSignalItem]:
    raw = json.loads(SAMPLE_FIXTURE_PATH.read_text(encoding="utf-8"))
    scoped = [a.strip() for a in (target_accounts or []) if a and a.strip()]
    now = datetime.now(timezone.utc)
    items: list[RawSignalItem] = []

    for idx, entry in enumerate(raw.get("jobs", [])):
        acct = scoped[idx % len(scoped)] if scoped else str(entry.get("account") or raw.get("default_account") or "Northstar Freight")
        title = str(entry.get("title") or "Job Posting").replace("{account}", acct)
        text = str(entry.get("text") or "").replace("{account}", acct)
        age_days = int(entry.get("age_days_ago", 7))
        url = str(entry.get("url") or f"https://jobs.lever.co/example/{idx}")
        items.append(
            RawSignalItem(
                urn=entry.get("urn") or make_stable_urn("job", acct, url),
                source="jobs",
                scope="account",
                activity_type="job_posting",
                target_account=acct,
                author_company=acct,
                title=title,
                text=text,
                post_url=url,
                published_at=(now - timedelta(days=age_days)).isoformat(),
                matched_query=build_ats_job_query(acct, ["modernization", "integration"]),
                metadata={"ats": entry.get("ats", "greenhouse")},
            )
        )
    return items


async def collect_job_signals(
    *,
    target_accounts: list[str],
    pain_keywords: list[str],
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    max_per_account: int = 4,
    mock: bool = True,
    progress_cb: Optional[ProgressCallback] = None,
) -> Tuple[list[RawSignalItem], dict[str, Any]]:
    """
    Pure async ATS Job Postings collector (MCP-ready).
    Queries major ATS hosts (`myworkdayjobs.com`, `greenhouse.io`, `lever.co`, `icims.com`)
    for funded hiring signals per target account.
    """
    if mock:
        items = load_mock_job_signals(target_accounts)
        return items, {"serper_requests": 0}

    settings = get_settings()
    if not settings.has_serper_key:
        return [], {"serper_requests": 0, "skipped": "SERPER_API_KEY not configured"}

    accounts = [a.strip() for a in target_accounts if a and a.strip()][:MAX_TARGET_ACCOUNTS]
    if not accounts:
        return [], {"serper_requests": 0, "skipped": "No target accounts provided for ATS job search"}

    await emit_progress(progress_cb, f"Jobs: scanning ATS boards for {len(accounts)} account(s)...")

    sem = asyncio.Semaphore(4)
    serper_calls = 0

    async with httpx.AsyncClient(timeout=25.0) as client:
        async def _fetch_account(account: str) -> list[RawSignalItem]:
            nonlocal serper_calls
            query = build_ats_job_query(account, pain_keywords)
            async with sem:
                serper_calls += 1
                organic = await serper_query(
                    client,
                    settings.serper_api_key,
                    query,
                    endpoint="search",
                    num=max_per_account,
                    max_age_days=max_age_days,
                )

            results: list[RawSignalItem] = []
            for item in organic[:max_per_account]:
                link = str(item.get("link") or "").strip()
                title = str(item.get("title") or "").strip()
                snippet = str(item.get("snippet") or "").strip()
                if not link or not (title or snippet):
                    continue
                pub_dt = parse_iso_datetime(item.get("date"))
                body = f"{title} — {snippet}".strip(" —")
                results.append(
                    RawSignalItem(
                        urn=make_stable_urn("job", account, link),
                        source="jobs",
                        scope="account",
                        activity_type="job_posting",
                        target_account=account,
                        author_company=account,
                        title=title[:180],
                        text=body,
                        post_url=link,
                        published_at=pub_dt.isoformat() if pub_dt else None,
                        matched_query=query,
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
