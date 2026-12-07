"""GitHub Public Organization & Repository Activity Collector (Free GitHub REST API)."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Tuple

import httpx

from app.config import (
    DEFAULT_MAX_AGE_DAYS,
    GITHUB_API_BASE_URL,
    MAX_TARGET_ACCOUNTS,
    SAMPLE_FIXTURE_PATH,
    get_settings,
)
from app.pipeline.apify_client import ProgressCallback, emit_progress
from app.schemas import RawSignalItem
from app.sources.utils import company_matches_target, make_stable_urn, parse_iso_datetime

GITHUB_SIGNAL_KEYWORDS = (
    "agent",
    "mcp",
    "llm",
    "ai",
    "rag",
    "data",
    "pipeline",
    "etl",
    "dbt",
    "airflow",
    "kafka",
    "spark",
    "snowflake",
    "databricks",
    "workflow",
    "automation",
    "integration",
    "erp",
    "modernization",
)


def _match_github_keywords(text: str) -> list[str]:
    low = (text or "").lower()
    return [kw for kw in GITHUB_SIGNAL_KEYWORDS if re.search(rf"\b{re.escape(kw)}\b", low)]


def load_mock_github_signals(target_accounts: Optional[list[str]] = None) -> list[RawSignalItem]:
    raw = json.loads(SAMPLE_FIXTURE_PATH.read_text(encoding="utf-8"))
    scoped = [a.strip() for a in (target_accounts or []) if a and a.strip()]
    now = datetime.now(timezone.utc)
    items: list[RawSignalItem] = []

    for idx, entry in enumerate(raw.get("github", [])):
        acct = scoped[idx % len(scoped)] if scoped else str(entry.get("account") or raw.get("default_account") or "Northstar Freight")
        title = str(entry.get("title") or "GitHub Repository").replace("{account}", acct)
        text = str(entry.get("text") or "").replace("{account}", acct)
        age_days = int(entry.get("age_days_ago", 8))
        url = str(entry.get("url") or f"https://github.com/example/repo-{idx}")
        items.append(
            RawSignalItem(
                urn=entry.get("urn") or make_stable_urn("gh", acct, url),
                source="github",
                scope="account",
                activity_type="github_repo",
                target_account=acct,
                author_company=acct,
                title=title,
                text=text,
                post_url=url,
                published_at=(now - timedelta(days=age_days)).isoformat(),
                matched_query=str(entry.get("org") or acct),
                metadata={"org": entry.get("org", ""), "repo": entry.get("repo", "")},
            )
        )
    return items


async def _discover_github_org(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    account_name: str,
) -> Tuple[Optional[str], int]:
    resp = await client.get(
        f"{GITHUB_API_BASE_URL}/search/users",
        headers=headers,
        params={"q": f"{account_name} type:org", "per_page": 3},
        timeout=15.0,
    )
    if not resp.is_success:
        return None, 1
    candidates = resp.json().get("items") or []
    calls = 1
    for cand in candidates:
        login = str(cand.get("login") or "").strip()
        if not login:
            continue
        if company_matches_target(login, account_name):
            return login, calls
        org_resp = await client.get(
            f"{GITHUB_API_BASE_URL}/orgs/{login}",
            headers=headers,
            timeout=15.0,
        )
        calls += 1
        if org_resp.is_success:
            org_name = str(org_resp.json().get("name") or "")
            if company_matches_target(org_name, account_name):
                return login, calls
    return None, calls


async def collect_github_signals(
    *,
    target_accounts: list[str],
    github_orgs: Optional[dict[str, str]] = None,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    max_repos_per_org: int = 3,
    mock: bool = True,
    progress_cb: Optional[ProgressCallback] = None,
) -> Tuple[list[RawSignalItem], dict[str, Any]]:
    """
    Pure async GitHub Org Activity collector (MCP-ready).
    Uses the free GitHub REST API (with optional `GITHUB_TOKEN`) to inspect recently
    updated public repositories and READMEs for AI agent, MCP, or data pipeline experiments.
    """
    if mock:
        items = load_mock_github_signals(target_accounts)
        return items, {"github_requests": 0}

    accounts = [a.strip() for a in target_accounts if a and a.strip()][:MAX_TARGET_ACCOUNTS]
    if not accounts:
        return [], {"github_requests": 0, "skipped": "No target accounts for GitHub org scan"}

    settings = get_settings()
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": settings.sec_user_agent,
    }
    if settings.has_github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"

    await emit_progress(
        progress_cb,
        f"GitHub: checking public org repos & READMEs for {len(accounts)} account(s)...",
    )

    org_overrides = {k.strip().lower(): v.strip() for k, v in (github_orgs or {}).items() if k and v}
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    gh_calls = 0
    collected: list[RawSignalItem] = []
    warnings: list[str] = []

    async with httpx.AsyncClient(timeout=20.0) as client:
        for account in accounts:
            try:
                org_login = org_overrides.get(account.lower())
                if not org_login:
                    org_login, disc_calls = await _discover_github_org(client, headers, account)
                    gh_calls += disc_calls
                if not org_login:
                    continue

                gh_calls += 1
                repos_resp = await client.get(
                    f"{GITHUB_API_BASE_URL}/orgs/{org_login}/repos",
                    headers=headers,
                    params={"sort": "pushed", "direction": "desc", "per_page": 10},
                    timeout=15.0,
                )
                if not repos_resp.is_success:
                    continue

                added = 0
                for repo in repos_resp.json():
                    if added >= max_repos_per_org:
                        break
                    if not isinstance(repo, dict) or repo.get("fork"):
                        continue
                    pushed_dt = parse_iso_datetime(repo.get("pushed_at") or repo.get("updated_at"))
                    if pushed_dt and pushed_dt < cutoff_dt:
                        continue

                    repo_name = str(repo.get("name") or "").strip()
                    desc = str(repo.get("description") or "").strip()
                    topics = repo.get("topics") or []
                    html_url = str(repo.get("html_url") or "").strip()
                    lang = str(repo.get("language") or "").strip()
                    meta_blob = f"{repo_name} {desc} {' '.join(str(t) for t in topics)}"
                    readme_excerpt = ""

                    # Pull README when repo metadata looks relevant (or for top 2 freshest repos)
                    if _match_github_keywords(meta_blob) or added < 2:
                        gh_calls += 1
                        rd_resp = await client.get(
                            f"{GITHUB_API_BASE_URL}/repos/{org_login}/{repo_name}/readme",
                            headers=headers,
                            timeout=15.0,
                        )
                        if rd_resp.is_success:
                            content_b64 = rd_resp.json().get("content") or ""
                            try:
                                decoded = base64.b64decode(content_b64).decode("utf-8", errors="ignore")
                                readme_excerpt = re.sub(r"\s+", " ", decoded).strip()[:500]
                            except Exception:
                                pass

                    combined = f"{meta_blob} {readme_excerpt}".strip()
                    if not _match_github_keywords(combined):
                        continue

                    body_parts = [f"GitHub repo {org_login}/{repo_name}"]
                    if lang:
                        body_parts.append(f"({lang})")
                    if desc:
                        body_parts.append(f"— {desc}")
                    if readme_excerpt:
                        body_parts.append(f"README: {readme_excerpt[:350]}")

                    collected.append(
                        RawSignalItem(
                            urn=make_stable_urn("gh", org_login, repo_name),
                            source="github",
                            scope="account",
                            activity_type="github_repo",
                            target_account=account,
                            author_company=account,
                            title=f"{org_login}/{repo_name}",
                            text=" ".join(body_parts),
                            post_url=html_url or f"https://github.com/{org_login}/{repo_name}",
                            published_at=pushed_dt.isoformat() if pushed_dt else None,
                            matched_query=f"github.com/{org_login}",
                            metadata={"org": org_login, "repo": repo_name, "language": lang},
                        )
                    )
                    added += 1
            except Exception as exc:
                warnings.append(f"GitHub {account}: {exc}")

    telemetry: dict[str, Any] = {"github_requests": gh_calls}
    if warnings:
        telemetry["warnings"] = warnings[:3]
    return collected, telemetry
