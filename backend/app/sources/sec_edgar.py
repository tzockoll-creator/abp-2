"""SEC Filings (Free EDGAR API, <=5 req/sec) & Earnings Call Highlights Collector."""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional, Tuple

import httpx

from app.config import (
    DEFAULT_MAX_AGE_DAYS,
    MAX_TARGET_ACCOUNTS,
    REPO_ROOT,
    SAMPLE_FIXTURE_PATH,
    SEC_ARCHIVES_BASE_URL,
    SEC_MAX_REQUESTS_PER_SECOND,
    SEC_SUBMISSIONS_URL,
    SEC_TICKERS_URL,
    get_settings,
)
from app.pipeline.apify_client import ProgressCallback, emit_progress
from app.schemas import RawSignalItem
from app.sources.serper_client import serper_query
from app.sources.utils import company_matches_target, make_stable_urn, parse_iso_datetime

SEC_TICKERS_CACHE_PATH = REPO_ROOT / "data" / "sec_company_tickers.json"
TARGET_SEC_FORMS = {"10-K", "10-Q", "8-K"}
SEC_FOCUS_TERMS = (
    "artificial intelligence",
    "ai ",
    "modernization",
    "erp",
    "data platform",
    "cloud migration",
    "digital transformation",
    "cost reduction",
    "restructuring",
    "automation",
    "legacy system",
    "enterprise architecture",
)


class _SecRateLimiter:
    """Enforces SEC EDGAR fair-access limit (<= 5 requests/second)."""

    def __init__(self, max_per_sec: int = SEC_MAX_REQUESTS_PER_SECOND) -> None:
        self._min_interval = 1.0 / max(1, max_per_sec)
        self._lock = asyncio.Lock()
        self._last_ts = 0.0

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_ts)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_ts = time.monotonic()


def build_earnings_call_query(account_name: str, pain_keywords: list[str]) -> str:
    clean_acct = account_name.replace('"', "").strip()
    terms = [k.replace('"', "").strip() for k in pain_keywords if k and k.strip()][:3]
    base_terms = ["AI", "modernization", "ERP", "data", "cost reduction"]
    merged = list(dict.fromkeys([*base_terms, *terms]))[:6]
    kw_clause = " OR ".join(f'"{t}"' for t in merged)
    return f'"{clean_acct}" ("earnings call" OR "earnings transcript") ({kw_clause})'


def resolve_cik_from_tickers(
    account_name: str,
    tickers_payload: dict[str, Any],
) -> Optional[Tuple[str, str, str]]:
    """
    Fuzzy-matches `account_name` against SEC `company_tickers.json`.
    Returns `(cik_10_digit, ticker, official_sec_title)` or `None` for private companies.
    """
    best: Optional[Tuple[str, str, str]] = None
    acct_low = account_name.strip().lower()
    for entry in tickers_payload.values():
        if not isinstance(entry, dict):
            continue
        sec_title = str(entry.get("title") or "").strip()
        ticker = str(entry.get("ticker") or "").strip()
        cik_raw = entry.get("cik_str")
        if not sec_title or cik_raw is None:
            continue
        cik_padded = str(cik_raw).zfill(10)
        if sec_title.lower() == acct_low:
            return cik_padded, ticker, sec_title
        if company_matches_target(sec_title, account_name) and best is None:
            best = (cik_padded, ticker, sec_title)
    return best


def extract_relevant_sec_excerpt(raw_html_or_text: str, form: str, company_title: str, filing_date: str) -> str:
    """Strips HTML and pulls the highest-signal paragraph mentioning modernization/AI/ERP/cost mandates."""
    plain = re.sub(r"<script[^>]*>.*?</script>", " ", raw_html_or_text, flags=re.IGNORECASE | re.DOTALL)
    plain = re.sub(r"<style[^>]*>.*?</style>", " ", plain, flags=re.IGNORECASE | re.DOTALL)
    plain = re.sub(r"<[^>]+>", "\n", plain)
    plain = re.sub(r"&nbsp;|&#160;", " ", plain)
    plain = re.sub(r"&amp;", "&", plain)

    paragraphs = [
        re.sub(r"\s+", " ", p).strip()
        for p in re.split(r"\n{2,}", plain)
        if len(p.strip()) >= 80
    ]
    best_para = ""
    best_hits = 0
    for para in paragraphs:
        low = para.lower()
        hits = sum(1 for term in SEC_FOCUS_TERMS if term in low)
        if hits > best_hits:
            best_hits = hits
            best_para = para

    if best_para:
        return f"{company_title} Form {form} ({filing_date}): {best_para[:700]}"
    return f"{company_title} filed Form {form} on {filing_date} with the SEC."


def load_mock_sec_signals(target_accounts: Optional[list[str]] = None) -> list[RawSignalItem]:
    raw = json.loads(SAMPLE_FIXTURE_PATH.read_text(encoding="utf-8"))
    scoped = [a.strip() for a in (target_accounts or []) if a and a.strip()]
    now = datetime.now(timezone.utc)
    items: list[RawSignalItem] = []

    for idx, entry in enumerate(raw.get("sec_edgar", [])):
        acct = scoped[idx % len(scoped)] if scoped else str(entry.get("account") or raw.get("default_account") or "Northstar Freight")
        act_type = "earnings_call" if entry.get("activity_type") == "earnings_call" else "sec_filing"
        title = str(entry.get("title") or "SEC Filing").replace("{account}", acct)
        text = str(entry.get("text") or "").replace("{account}", acct)
        age_days = int(entry.get("age_days_ago", 15))
        url = str(entry.get("url") or f"https://www.sec.gov/Archives/edgar/data/000000/{idx}")
        items.append(
            RawSignalItem(
                urn=entry.get("urn") or make_stable_urn(act_type, acct, url),
                source="sec_edgar",
                scope="account",
                activity_type=act_type,
                target_account=acct,
                author_company=acct,
                title=title,
                text=text,
                post_url=url,
                published_at=(now - timedelta(days=age_days)).isoformat(),
                matched_query=str(entry.get("matched_query") or ""),
                metadata={"form": entry.get("form", "")},
            )
        )
    return items


async def _load_sec_tickers(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    limiter: _SecRateLimiter,
    cache_path: Path = SEC_TICKERS_CACHE_PATH,
) -> Tuple[dict[str, Any], int]:
    if cache_path.exists():
        age_sec = time.time() - cache_path.stat().st_mtime
        if age_sec < 86400:
            try:
                return json.loads(cache_path.read_text(encoding="utf-8")), 0
            except Exception:
                pass
    await limiter.acquire()
    resp = await client.get(SEC_TICKERS_URL, headers=headers, timeout=20.0)
    resp.raise_for_status()
    data = resp.json()
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(data), encoding="utf-8")
    except Exception:
        pass
    return data, 1


async def collect_sec_and_earnings_signals(
    *,
    target_accounts: list[str],
    pain_keywords: list[str],
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    max_filings_per_account: int = 2,
    mock: bool = True,
    progress_cb: Optional[ProgressCallback] = None,
) -> Tuple[list[RawSignalItem], dict[str, Any]]:
    """
    Pure async SEC EDGAR & Earnings Call collector (MCP-ready).
    - Resolves public accounts to CIK via SEC EDGAR (`<= 5 req/sec`, custom `SEC_USER_AGENT`).
    - Pulls recent 10-K, 10-Q, and 8-K filings & extracts modernization/AI/ERP/cost excerpts.
    - Also queries Serper for recent earnings call transcript highlights when `SERPER_API_KEY` is set.
    """
    if mock:
        items = load_mock_sec_signals(target_accounts)
        return items, {"sec_requests": 0, "serper_requests": 0}

    accounts = [a.strip() for a in target_accounts if a and a.strip()][:MAX_TARGET_ACCOUNTS]
    if not accounts:
        return [], {"sec_requests": 0, "serper_requests": 0, "skipped": "No target accounts for SEC/Earnings"}

    settings = get_settings()
    sec_headers = {
        "User-Agent": settings.sec_user_agent,
        "Accept-Encoding": "gzip, deflate",
    }
    limiter = _SecRateLimiter(SEC_MAX_REQUESTS_PER_SECOND)
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=max_age_days)

    await emit_progress(
        progress_cb,
        f"SEC & Earnings: resolving filings & transcripts for {len(accounts)} account(s)...",
    )

    sec_calls = 0
    serper_calls = 0
    collected: list[RawSignalItem] = []
    warnings: list[str] = []

    async with httpx.AsyncClient(timeout=25.0) as client:
        tickers_data: dict[str, Any] = {}
        try:
            tickers_data, calls = await _load_sec_tickers(client, sec_headers, limiter)
            sec_calls += calls
        except Exception as exc:
            warnings.append(f"SEC tickers fetch failed: {exc}")

        for account in accounts:
            # 1. Free SEC EDGAR 10-K / 10-Q / 8-K
            if tickers_data:
                resolved = resolve_cik_from_tickers(account, tickers_data)
                if resolved:
                    cik_padded, ticker, sec_title = resolved
                    try:
                        await limiter.acquire()
                        sec_calls += 1
                        sub_resp = await client.get(
                            SEC_SUBMISSIONS_URL.format(cik=cik_padded),
                            headers=sec_headers,
                            timeout=20.0,
                        )
                        if sub_resp.is_success:
                            recent = ((sub_resp.json().get("filings") or {}).get("recent")) or {}
                            forms = recent.get("form") or []
                            dates = recent.get("filingDate") or []
                            accessions = recent.get("accessionNumber") or []
                            primary_docs = recent.get("primaryDocument") or []
                            cik_int = str(int(cik_padded))
                            added = 0

                            for form, fdate, acc, doc in zip(forms, dates, accessions, primary_docs):
                                if added >= max_filings_per_account:
                                    break
                                if form not in TARGET_SEC_FORMS:
                                    continue
                                dt = parse_iso_datetime(fdate)
                                if dt and dt < cutoff_dt:
                                    continue
                                acc_nodash = str(acc).replace("-", "")
                                filing_url = f"{SEC_ARCHIVES_BASE_URL}/{cik_int}/{acc_nodash}/{doc}"
                                excerpt = f"{sec_title} ({ticker}) filed Form {form} on {fdate}."

                                try:
                                    await limiter.acquire()
                                    sec_calls += 1
                                    doc_resp = await client.get(
                                        filing_url,
                                        headers={**sec_headers, "Range": "bytes=0-262144"},
                                        timeout=20.0,
                                    )
                                    if doc_resp.status_code in (200, 206):
                                        excerpt = extract_relevant_sec_excerpt(
                                            doc_resp.text[:262144],
                                            str(form),
                                            f"{sec_title} ({ticker})",
                                            str(fdate),
                                        )
                                except Exception:
                                    pass

                                collected.append(
                                    RawSignalItem(
                                        urn=make_stable_urn("sec", cik_padded, str(acc)),
                                        source="sec_edgar",
                                        scope="account",
                                        activity_type="sec_filing",
                                        target_account=account,
                                        author_company=account,
                                        title=f"{ticker or account} Form {form} ({fdate})",
                                        text=excerpt,
                                        post_url=filing_url,
                                        published_at=dt.isoformat() if dt else None,
                                        matched_query=f"SEC EDGAR CIK {cik_padded}",
                                        metadata={"cik": cik_padded, "ticker": ticker, "form": form},
                                    )
                                )
                                added += 1
                    except Exception as exc:
                        warnings.append(f"SEC {account}: {exc}")

            # 2. Serper earnings call transcript highlights (optional when SERPER_API_KEY set)
            if settings.has_serper_key:
                try:
                    eq = build_earnings_call_query(account, pain_keywords)
                    serper_calls += 1
                    hits = await serper_query(
                        client,
                        settings.serper_api_key,
                        eq,
                        endpoint="search",
                        num=2,
                        max_age_days=max_age_days,
                    )
                    for hit in hits[:2]:
                        link = str(hit.get("link") or "").strip()
                        title = str(hit.get("title") or "").strip()
                        snippet = str(hit.get("snippet") or "").strip()
                        if not link or not snippet:
                            continue
                        pub_dt = parse_iso_datetime(hit.get("date"))
                        collected.append(
                            RawSignalItem(
                                urn=make_stable_urn("earnings", account, link),
                                source="sec_edgar",
                                scope="account",
                                activity_type="earnings_call",
                                target_account=account,
                                author_company=account,
                                title=title[:180],
                                text=f"{title} — {snippet}".strip(" —"),
                                post_url=link,
                                published_at=pub_dt.isoformat() if pub_dt else None,
                                matched_query=eq,
                            )
                        )
                except Exception as exc:
                    warnings.append(f"Earnings {account}: {exc}")

    telemetry: dict[str, Any] = {"sec_requests": sec_calls, "serper_requests": serper_calls}
    if warnings:
        telemetry["warnings"] = warnings[:5]
    return collected, telemetry
