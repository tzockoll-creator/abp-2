"""Conference Speaker Abstracts & YouTube Tech Talks Collector (Serper /search)."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Tuple

import httpx

from app.config import DEFAULT_MAX_AGE_DAYS, MAX_TARGET_ACCOUNTS, SAMPLE_FIXTURE_PATH, get_settings
from app.pipeline.apify_client import ProgressCallback, emit_progress
from app.schemas import RawSignalItem
from app.sources.serper_client import serper_query
from app.sources.utils import make_stable_urn, parse_iso_datetime

SPEAKER_TITLE_RE = re.compile(
    r"([A-Z][a-z]+(?:\s+[A-Z][a-z.'-]+){1,2})\s*[,–\-|]\s*"
    r"((?:Chief|SVP|EVP|VP|Vice President|Head|Director|Principal|Staff|Senior|Lead)[^,|•\n]{2,60})",
)


def build_conference_speaker_query(account_name: str, year: int = 2026) -> str:
    clean_acct = account_name.replace('"', "").strip()
    return f'"{clean_acct}" ("speaker" OR "session" OR "panel") ("AI" OR "data" OR "architecture" OR "supply chain") {year}'


def build_youtube_talk_query(account_name: str) -> str:
    clean_acct = account_name.replace('"', "").strip()
    return f'site:youtube.com "{clean_acct}" ("VP" OR "Director" OR "Architect") ("AI" OR "data")'


def extract_speaker_and_title(title: str, snippet: str, account_name: str) -> Tuple[str, str]:
    """Extracts (speaker_name, speaker_title) from a conference agenda or YouTube talk snippet."""
    for source_text in (f"{title} — {snippet}", snippet, title):
        m = SPEAKER_TITLE_RE.search(source_text or "")
        if m:
            name = m.group(1).strip()
            role = m.group(2).strip(" -–|,.")
            return name[:100], role[:120]
    return f"{account_name} Speaker", "Technology Leader"


def load_mock_talk_signals(target_accounts: Optional[list[str]] = None) -> list[RawSignalItem]:
    raw = json.loads(SAMPLE_FIXTURE_PATH.read_text(encoding="utf-8"))
    scoped = [a.strip() for a in (target_accounts or []) if a and a.strip()]
    now = datetime.now(timezone.utc)
    items: list[RawSignalItem] = []

    for idx, entry in enumerate(raw.get("talks", [])):
        acct = scoped[idx % len(scoped)] if scoped else str(entry.get("account") or raw.get("default_account") or "Northstar Freight")
        speaker_name = str(entry.get("speaker_name") or "Elena Rodriguez")
        speaker_title = str(entry.get("speaker_title") or "Director of Revenue & Order Operations")
        title = str(entry.get("title") or "Tech Talk").replace("{account}", acct)
        text = str(entry.get("text") or "").replace("{account}", acct)
        age_days = int(entry.get("age_days_ago", 12))
        url = str(entry.get("url") or f"https://www.youtube.com/watch?v=mock{idx}")
        items.append(
            RawSignalItem(
                urn=entry.get("urn") or make_stable_urn("talk", acct, url),
                source="talks",
                scope="person",
                activity_type="talk",
                target_account=acct,
                title=title,
                text=text,
                post_url=url,
                published_at=(now - timedelta(days=age_days)).isoformat(),
                matched_query=build_conference_speaker_query(acct),
                contact_name=speaker_name,
                contact_title=speaker_title,
                author_headline=f"{speaker_title} at {acct}",
                author_company=acct,
                linkedin_url=str(entry.get("linkedin_url") or ""),
                metadata={"event": entry.get("event", "")},
            )
        )
    return items


async def collect_talk_signals(
    *,
    target_accounts: list[str],
    pain_keywords: Optional[list[str]] = None,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    max_per_account: int = 3,
    mock: bool = True,
    progress_cb: Optional[ProgressCallback] = None,
) -> Tuple[list[RawSignalItem], dict[str, Any]]:
    """
    Pure async Conference Speaker & YouTube Tech Talk collector (MCP-ready).
    Emits `person`-scoped signals with extracted speaker name, title, event/video title,
    and abstract/transcript snippet.
    """
    if mock:
        items = load_mock_talk_signals(target_accounts)
        return items, {"serper_requests": 0}

    settings = get_settings()
    if not settings.has_serper_key:
        return [], {"serper_requests": 0, "skipped": "SERPER_API_KEY not configured"}

    accounts = [a.strip() for a in target_accounts if a and a.strip()][:MAX_TARGET_ACCOUNTS]
    if not accounts:
        return [], {"serper_requests": 0, "skipped": "No target accounts provided for Talks & YouTube"}

    await emit_progress(
        progress_cb,
        f"Talks & YouTube: searching conference sessions & videos for {len(accounts)} account(s)...",
    )

    sem = asyncio.Semaphore(4)
    serper_calls = 0

    async with httpx.AsyncClient(timeout=25.0) as client:
        async def _fetch_account(account: str) -> list[RawSignalItem]:
            nonlocal serper_calls
            conf_q = build_conference_speaker_query(account)
            yt_q = build_youtube_talk_query(account)
            results: list[RawSignalItem] = []
            seen_urls: set[str] = set()

            for q in (conf_q, yt_q):
                async with sem:
                    serper_calls += 1
                    hits = await serper_query(
                        client,
                        settings.serper_api_key,
                        q,
                        endpoint="search",
                        num=max_per_account,
                        max_age_days=max(max_age_days, 180),
                    )
                for hit in hits[:max_per_account]:
                    link = str(hit.get("link") or "").strip()
                    title = str(hit.get("title") or "").strip()
                    snippet = str(hit.get("snippet") or "").strip()
                    if not link or link.lower() in seen_urls or not (title or snippet):
                        continue
                    seen_urls.add(link.lower())
                    speaker_name, speaker_title = extract_speaker_and_title(title, snippet, account)
                    pub_dt = parse_iso_datetime(hit.get("date"))
                    body = f"{title} — {snippet}".strip(" —")
                    results.append(
                        RawSignalItem(
                            urn=make_stable_urn("talk", account, link),
                            source="talks",
                            scope="person",
                            activity_type="talk",
                            target_account=account,
                            title=title[:180],
                            text=body,
                            post_url=link,
                            published_at=pub_dt.isoformat() if pub_dt else None,
                            matched_query=q,
                            contact_name=speaker_name,
                            contact_title=speaker_title,
                            author_headline=f"{speaker_title} at {account}",
                            author_company=account,
                            linkedin_url="",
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
