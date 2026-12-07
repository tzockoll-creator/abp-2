"""Unit tests for all new multi-source MCP-ready collectors (jobs, news, sec_edgar, talks, github)."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.sources import github, jobs, news, sec_edgar, serper_client, talks


def test_serper_free_tier_operator_stripping() -> None:
    q = '(site:myworkdayjobs.com OR site:greenhouse.io) "AT&T" ("AI" OR "ERP")'
    stripped = serper_client.strip_restricted_operators(q)
    assert "site:" not in stripped
    assert "myworkdayjobs" in stripped
    assert "AT&T" in stripped


@pytest.mark.asyncio
async def test_jobs_collector_parses_ats_results_into_raw_signal_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SERPER_API_KEY", "test-serper-key")

    async def fake_serper(client, api_key, query, **kwargs):
        assert "site:myworkdayjobs.com" in query
        assert "site:greenhouse.io" in query
        assert "site:lever.co" in query
        assert "site:icims.com" in query
        return [
            {
                "title": "Principal Architect, ERP Modernization - Academy Sports",
                "link": "https://academy.wd5.myworkdayjobs.com/careers/job/12345",
                "snippet": "Lead legacy ERP migration and automate manual reconciliation workflows.",
                "date": "2026-12-01",
            }
        ]

    monkeypatch.setattr(jobs, "serper_query", fake_serper)
    items, telemetry = await jobs.collect_job_signals(
        target_accounts=["Academy Sports"],
        pain_keywords=["ERP", "modernization"],
        mock=False,
    )
    assert len(items) == 1
    assert items[0].source == "jobs"
    assert items[0].scope == "account"
    assert items[0].activity_type == "job_posting"
    assert items[0].target_account == "Academy Sports"
    assert telemetry["serper_requests"] == 1


@pytest.mark.asyncio
async def test_news_and_blogs_collector_queries_news_and_eng_blogs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SERPER_API_KEY", "test-serper-key")
    recorded_endpoints: list[str] = []

    async def fake_serper(client, api_key, query, *, endpoint="search", **kwargs):
        recorded_endpoints.append(endpoint)
        if endpoint == "news":
            return [
                {
                    "title": "Keurig Dr Pepper Appoints New CIO",
                    "link": "https://news.example.com/kdp-cio",
                    "snippet": "Appointed new CIO to lead enterprise modernization.",
                    "source": "CIO Dive",
                    "date": "2026-11-28",
                }
            ]
        assert "site:medium.com" in query
        assert "inurl:engineering" in query
        return [
            {
                "title": "Modernizing Data Pipelines at Keurig Dr Pepper",
                "link": "https://medium.com/kdp-eng/modernizing-data-pipelines",
                "snippet": "How we replaced brittle custom connectors.",
                "date": "2026-11-20",
            }
        ]

    monkeypatch.setattr(news, "serper_query", fake_serper)
    items, telemetry = await news.collect_news_and_blog_signals(
        target_accounts=["Keurig Dr Pepper"],
        pain_keywords=["AI", "data"],
        mock=False,
    )
    assert recorded_endpoints == ["news", "search"]
    assert {i.activity_type for i in items} == {"news", "blog"}
    assert all(i.source == "news_blogs" and i.scope == "account" for i in items)
    assert telemetry["serper_requests"] == 2


def test_sec_edgar_cik_resolution_and_excerpt_extraction() -> None:
    tickers = {
        "0": {"cik_str": 732717, "ticker": "T", "title": "AT&T INC."},
        "1": {"cik_str": 1418135, "ticker": "KDP", "title": "Keurig Dr Pepper Inc."},
    }
    resolved = sec_edgar.resolve_cik_from_tickers("Keurig Dr Pepper", tickers)
    assert resolved is not None
    cik, ticker, title = resolved
    assert cik == "0001418135"
    assert ticker == "KDP"

    html = (
        "<html><body><p>Standard boilerplate cover page text with fewer keywords.</p>\n\n"
        "<p>In fiscal 2026, management launched a multi-year digital transformation and ERP modernization "
        "program leveraging artificial intelligence and automation to achieve $200M in cost reduction.</p></body></html>"
    )
    excerpt = sec_edgar.extract_relevant_sec_excerpt(html, "10-K", "Keurig Dr Pepper (KDP)", "2026-11-15")
    assert "ERP modernization" in excerpt
    assert "artificial intelligence" in excerpt


@pytest.mark.asyncio
async def test_talks_collector_extracts_person_scoped_speaker_signals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SERPER_API_KEY", "test-serper-key")

    async def fake_serper(client, api_key, query, **kwargs):
        if "site:youtube.com" in query:
            return [
                {
                    "title": "Enterprise AI Architecture — Priya Nair, VP of Engineering at Alkami Technology",
                    "link": "https://www.youtube.com/watch?v=abc123",
                    "snippet": "Priya Nair, VP of Engineering discusses moving to an AI-native SDLC.",
                }
            ]
        return []

    monkeypatch.setattr(talks, "serper_query", fake_serper)
    items, telemetry = await talks.collect_talk_signals(
        target_accounts=["Alkami Technology"],
        mock=False,
    )
    assert len(items) == 1
    assert items[0].source == "talks"
    assert items[0].scope == "person"
    assert items[0].activity_type == "talk"
    assert items[0].contact_name == "Priya Nair"
    assert "VP of Engineering" in items[0].contact_title
    assert telemetry["serper_requests"] == 2


@pytest.mark.asyncio
async def test_github_collector_reads_org_repos_and_readme(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recent_push = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    readme_b64 = base64.b64encode(
        b"# Enterprise MCP Agent\nInternal AI agent and MCP server for governed data pipelines."
    ).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/orgs/att-eng/repos":
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "enterprise-mcp-agent",
                        "description": "AI agent and MCP orchestration POC",
                        "html_url": "https://github.com/att-eng/enterprise-mcp-agent",
                        "pushed_at": recent_push,
                        "language": "Python",
                        "topics": ["mcp", "ai-agent"],
                        "fork": False,
                    }
                ],
            )
        if request.url.path == "/repos/att-eng/enterprise-mcp-agent/readme":
            return httpx.Response(200, json={"content": readme_b64})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    orig_client = httpx.AsyncClient

    def patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(github.httpx, "AsyncClient", patched_client)

    items, telemetry = await github.collect_github_signals(
        target_accounts=["AT&T"],
        github_orgs={"AT&T": "att-eng"},
        mock=False,
    )
    assert len(items) == 1
    assert items[0].source == "github"
    assert items[0].scope == "account"
    assert items[0].activity_type == "github_repo"
    assert "MCP" in items[0].text
    assert telemetry["github_requests"] >= 2
