"""Centralized configuration and environment loading for signal-watch."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = BACKEND_ROOT / "fixtures"
SAMPLE_FIXTURE_PATH = FIXTURES_DIR / "sample_run.json"

GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_FALLBACK_MODELS = (
    "gemini-3.5-flash",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
)

APIFY_BASE_URL = "https://api.apify.com/v2"
APIFY_POST_SEARCH_ACTOR = "harvestapi~linkedin-post-search"
APIFY_PROFILE_SCRAPER_ACTOR = "harvestapi~linkedin-profile-scraper"

SERPER_SEARCH_URL = "https://google.serper.dev/search"
SERPER_NEWS_URL = "https://google.serper.dev/news"

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SEC_ARCHIVES_BASE_URL = "https://www.sec.gov/Archives/edgar/data"
SEC_DEFAULT_USER_AGENT = "SignalWatch research@signal-watch.local"
SEC_MAX_REQUESTS_PER_SECOND = 5

GITHUB_API_BASE_URL = "https://api.github.com"

ALL_SOURCES = ("linkedin", "jobs", "news_blogs", "sec_edgar", "talks", "github")
DEFAULT_SOURCES = ("linkedin", "jobs", "news_blogs")

DEFAULT_MAX_POSTS_PER_QUERY = 15
DEFAULT_MAX_COMMENTS_PER_POST = 10
DEFAULT_MAX_AGE_DAYS = 90
MAX_TARGET_ACCOUNTS = 50
APIFY_MAX_COMPANIES_PER_RUN = 5
MAX_ENRICH_WINNERS = 15
ENRICH_CONFIDENCE_THRESHOLD = 0.75
CLASSIFIER_BATCH_SIZE = 20
APIFY_MAX_WAIT_SECONDS = 1800.0  # 30 minutes
SCORING_VERSION = "v2"
DEFAULT_MAX_RETRIES_PER_SCAN = 3
DEFAULT_MAX_DAILY_SPEND_USD = 25.0

# Conservative unit cost estimates for spend tracking & budget guards (USD)
COST_PER_APIFY_RUN_USD = 0.05
COST_PER_SERPER_REQ_USD = 0.001
COST_PER_GEMINI_REQ_USD = 0.002


def estimate_scan_cost_usd(stats: dict[str, object], *, mode: str) -> float:
    """Computes an approximate USD provider spend estimate from scan telemetry."""
    if mode != "live":
        return 0.0
    apify_runs = int(stats.get("apify_actor_runs") or 0)  # type: ignore[arg-type]
    serper_reqs = int(stats.get("serper_requests") or 0)  # type: ignore[arg-type]
    gemini_reqs = int(stats.get("gemini_requests") or 0)  # type: ignore[arg-type]
    total = (
        apify_runs * COST_PER_APIFY_RUN_USD
        + serper_reqs * COST_PER_SERPER_REQ_USD
        + gemini_reqs * COST_PER_GEMINI_REQ_USD
    )
    return round(total, 4)


@dataclass(frozen=True)
class Settings:
    db_path: Path
    gemini_api_key: str
    apify_api_token: str
    serper_api_key: str
    sec_user_agent: str
    github_token: str
    max_daily_live_scans: int
    gemini_model: str = GEMINI_MODEL
    scoring_version: str = SCORING_VERSION
    max_retries_per_scan: int = DEFAULT_MAX_RETRIES_PER_SCAN
    max_daily_spend_usd: float = DEFAULT_MAX_DAILY_SPEND_USD

    @property
    def has_gemini_key(self) -> bool:
        return bool(self.gemini_api_key.strip())

    @property
    def has_apify_token(self) -> bool:
        return bool(self.apify_api_token.strip())

    @property
    def has_serper_key(self) -> bool:
        return bool(self.serper_api_key.strip())

    @property
    def has_sec_user_agent(self) -> bool:
        return bool(self.sec_user_agent.strip())

    @property
    def has_github_token(self) -> bool:
        return bool(self.github_token.strip())

    def source_readiness(self) -> dict[str, bool]:
        return {
            "linkedin": self.has_apify_token,
            "jobs": self.has_serper_key,
            "news_blogs": self.has_serper_key,
            "sec_edgar": self.has_sec_user_agent,
            "talks": self.has_serper_key,
            "github": True,  # Works unauthenticated (60 req/hr) or with GITHUB_TOKEN
        }

    def missing_live_keys(self, sources: list[str] | tuple[str, ...] | None = None) -> list[str]:
        missing: list[str] = []
        if not self.has_gemini_key:
            missing.append("GEMINI_API_KEY")
        selected = set(sources or ("linkedin",))
        if "linkedin" in selected and not self.has_apify_token:
            missing.append("APIFY_API_TOKEN")
        # Only fail hard if EVERY selected non-LinkedIn source requires Serper and Serper is missing
        serper_only_sources = {"jobs", "news_blogs", "talks"}
        if selected and selected.issubset(serper_only_sources) and not self.has_serper_key:
            missing.append("SERPER_API_KEY")
        return missing


def get_settings() -> Settings:
    env_file = REPO_ROOT / ".env"
    file_env = dotenv_values(env_file) if env_file.exists() else {}

    def _get(name: str, default: str = "") -> str:
        if name in os.environ:
            return os.environ[name].strip()
        raw = file_env.get(name)
        return raw.strip() if isinstance(raw, str) else default

    raw_db = _get("SIGNAL_WATCH_DB_PATH")
    db_path = Path(raw_db) if raw_db else (REPO_ROOT / "data" / "signals.db")

    raw_budget = _get("MAX_DAILY_LIVE_SCANS", "25")
    try:
        max_daily = max(1, int(raw_budget))
    except ValueError:
        max_daily = 25

    sec_ua = _get("SEC_USER_AGENT", SEC_DEFAULT_USER_AGENT) or SEC_DEFAULT_USER_AGENT

    raw_retries = _get("MAX_RETRIES_PER_SCAN", str(DEFAULT_MAX_RETRIES_PER_SCAN))
    try:
        max_retries = max(1, min(10, int(raw_retries)))
    except ValueError:
        max_retries = DEFAULT_MAX_RETRIES_PER_SCAN

    raw_spend = _get("MAX_DAILY_ESTIMATED_SPEND_USD", str(DEFAULT_MAX_DAILY_SPEND_USD))
    try:
        max_spend = max(0.0, float(raw_spend))
    except ValueError:
        max_spend = DEFAULT_MAX_DAILY_SPEND_USD

    return Settings(
        db_path=db_path,
        gemini_api_key=_get("GEMINI_API_KEY"),
        apify_api_token=_get("APIFY_API_TOKEN"),
        serper_api_key=_get("SERPER_API_KEY"),
        sec_user_agent=sec_ua,
        github_token=_get("GITHUB_TOKEN"),
        max_daily_live_scans=max_daily,
        gemini_model=_get("GEMINI_MODEL", GEMINI_MODEL) or GEMINI_MODEL,
        scoring_version=_get("SCORING_VERSION", SCORING_VERSION) or SCORING_VERSION,
        max_retries_per_scan=max_retries,
        max_daily_spend_usd=max_spend,
    )
