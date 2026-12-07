"""Shared async Serper.dev client for /search and /news with free-tier operator fallback."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Literal, Optional

import httpx

from app.config import SERPER_NEWS_URL, SERPER_SEARCH_URL

logger = logging.getLogger("signal_watch.serper")


def map_age_days_to_tbs(max_age_days: int) -> Optional[str]:
    if max_age_days <= 1:
        return "qdr:d"
    if max_age_days <= 7:
        return "qdr:w"
    if max_age_days <= 35:
        return "qdr:m"
    if max_age_days <= 370:
        return "qdr:y"
    return None


def strip_restricted_operators(query: str) -> str:
    """
    Removes Google X-Ray operators (`site:...`, `inurl:...`) if a Serper free-tier
    account returns HTTP 400 'Query pattern not allowed for free accounts', keeping
    the underlying host/topic tokens so the collector degrades gracefully.
    """
    simplified = re.sub(r"\bsite:([a-z0-9.-]+)", lambda m: m.group(1).split(".")[0], query, flags=re.IGNORECASE)
    simplified = re.sub(r"\binurl:([a-z0-9/_-]+)", r"\1", simplified, flags=re.IGNORECASE)
    simplified = re.sub(r"\(\s*OR\s*", "(", simplified, flags=re.IGNORECASE)
    simplified = re.sub(r"\s{2,}", " ", simplified).strip()
    return simplified


async def serper_query(
    client: httpx.AsyncClient,
    api_key: str,
    query: str,
    *,
    endpoint: Literal["search", "news"] = "search",
    num: int = 8,
    max_age_days: Optional[int] = None,
) -> list[dict[str, Any]]:
    """
    Executes a single Serper `/search` or `/news` query.
    Returns normalized list of organic/news dicts; degrades cleanly on Serper free-tier
    operator rejections by retrying once without `site:`/`inurl:` operators.
    """
    url = SERPER_NEWS_URL if endpoint == "news" else SERPER_SEARCH_URL
    headers = {
        "X-API-KEY": api_key,
        "Content-Type": "application/json",
    }

    async def _post(q: str) -> httpx.Response:
        payload: dict[str, Any] = {"q": q, "num": max(1, min(20, num))}
        if max_age_days is not None:
            tbs = map_age_days_to_tbs(max_age_days)
            if tbs:
                payload["tbs"] = tbs
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                resp = await client.post(url, headers=headers, json=payload, timeout=20.0)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                return resp
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < 2:
                    await asyncio.sleep(1.5 * (attempt + 1))
        assert last_exc is not None
        raise last_exc

    resp = await _post(query)
    if resp.status_code == 400 and "not allowed" in resp.text.lower():
        fallback_q = strip_restricted_operators(query)
        if fallback_q and fallback_q != query:
            logger.info("Serper free-tier rejected operators; retrying simplified query: %s", fallback_q)
            resp = await _post(fallback_q)

    if resp.is_error:
        detail = resp.text.strip()[:240]
        raise RuntimeError(f"Serper {endpoint} error ({resp.status_code}): {detail}")

    data = resp.json() if resp.content else {}
    if endpoint == "news":
        items = data.get("news") or data.get("organic") or []
    else:
        items = data.get("organic") or []
    return items if isinstance(items, list) else []
