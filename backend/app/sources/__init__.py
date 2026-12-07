"""Pure-Python MCP-ready multi-source signal collectors returning unified `RawSignalItem` lists."""

from __future__ import annotations

from app.sources.github import collect_github_signals
from app.sources.jobs import collect_job_signals
from app.sources.linkedin import collect_linkedin_signals
from app.sources.news import collect_news_and_blog_signals
from app.sources.sec_edgar import collect_sec_and_earnings_signals
from app.sources.talks import collect_talk_signals

__all__ = [
    "collect_linkedin_signals",
    "collect_job_signals",
    "collect_news_and_blog_signals",
    "collect_sec_and_earnings_signals",
    "collect_talk_signals",
    "collect_github_signals",
]
