"""Pydantic v2 models for REST API contracts, unified multi-source signals, and Gemini outputs."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

ScanMode = Literal["mock", "live"]
ScanStatus = Literal[
    "queued", "running", "completed", "partial", "interrupted", "cancelled", "failed"
]
SourceOutcomeStatus = Literal["succeeded", "empty", "skipped", "failed"]
SignalSource = Literal["linkedin", "jobs", "news_blogs", "sec_edgar", "talks", "github"]
SignalScope = Literal["person", "account"]
ActivityType = Literal[
    "post",
    "comment",
    "job_posting",
    "news",
    "blog",
    "sec_filing",
    "earnings_call",
    "talk",
    "github_repo",
]
SignalStatus = Literal["new", "queued", "reviewed", "actioned", "dismissed"]
DismissReason = Literal[
    "Off-target company",
    "Generic fluff",
    "Wrong persona",
    "Bad outreach angle",
    "Other",
]
AuthorRoleFit = Literal[
    "Decision Maker",
    "Champion",
    "Practitioner",
    "Vendor/Agency",
    "Unknown",
]


# ---------------------------------------------------------------------------
# Gemini Structured Output Schemas
# ---------------------------------------------------------------------------


class PainQueryPlan(BaseModel):
    """Stage 1 structured output from gemini-3.5-flash-lite."""

    search_queries: list[str] = Field(
        ...,
        min_length=1,
        max_length=6,
        description="3 to 5 realistic buyer-language LinkedIn post search queries (natural phrases & Boolean ORs).",
    )
    account_signal_keywords: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="3 to 5 crisp technical/pain keywords for ATS job postings, news, engineering blogs, SEC/earnings, and GitHub.",
    )
    pain_indicators: list[str] = Field(
        ...,
        min_length=1,
        max_length=8,
        description="3 to 5 concrete operational symptoms, bottlenecks, or buying triggers to score against.",
    )
    ideal_personas: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="3 to 5 likely buyer or champion archetypes used post-scoring for persona alignment.",
    )
    exclude_vendor_terms: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="2 to 5 terms/phrases that typically signal a competing vendor or agency pitching this space.",
    )
    excluded_persona_keywords: list[str] = Field(
        default_factory=list,
        max_length=12,
        description="Job-title keywords to exclude as non-buyers for this pitch (e.g. 'sales director', 'account executive', 'recruiter').",
    )
    resolved_companies: list[str] = Field(
        default_factory=list,
        max_length=50,
        description="Canonical public LinkedIn company names fuzzy-resolved from target_accounts (fixing typos, legal entities, abbreviations, and truncated CRM names; no commas).",
    )

    @field_validator(
        "search_queries",
        "account_signal_keywords",
        "pain_indicators",
        "ideal_personas",
        "exclude_vendor_terms",
        "excluded_persona_keywords",
        "resolved_companies",
    )
    @classmethod
    def strip_empty_items(cls, values: list[str]) -> list[str]:
        return [v.strip() for v in values if v and v.strip()]


class SignalEvaluation(BaseModel):
    """Single-item semantic evaluation + Persona Back-In schema."""

    is_relevant: bool = Field(
        ...,
        description="True ONLY if the item expresses genuine buyer pain, funded initiative, or relevant strategic trigger—NEVER true for vendors/agencies or throwaway social/RSVP comments.",
    )
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Buying-intent confidence score from 0.0 (noise/vendor/throwaway) to 1.0 (explicit active buying pain or funded mandate).",
    )
    signal_type: str = Field(
        ...,
        min_length=2,
        max_length=80,
        description="Short label e.g. 'Active Evaluation', 'Acute Workflow Pain', 'Funded Hiring', 'Executive Mandate', 'Tech Modernization', 'Vendor Pitch', or 'Unrelated'.",
    )
    reasoning: str = Field(
        default="",
        max_length=500,
        description="1-sentence explanation of why this activity was scored at this confidence level.",
    )
    evidence_quote: str = Field(
        ...,
        description="Verbatim quote copied directly from the activity text evidencing the signal.",
    )
    suggested_angle: str = Field(
        ...,
        description="Tailored 2-3 sentence cold email or DM opener referencing their specific comment/post/job/filing/talk naturally without cliches.",
    )
    linkedin_note: str = Field(
        default="",
        max_length=300,
        description="Concise LinkedIn connection request note (strictly <= 280 characters).",
    )
    author_role_fit: AuthorRoleFit = Field(
        default="Unknown",
        description="Buyer persona classification backed out of the author's headline/title (or 'Unknown' for account-scoped items).",
    )
    inferred_title: str = Field(
        default="",
        max_length=160,
        description="Cleaned job title extracted from the author's headline, talk abstract, or context.",
    )
    inferred_company: str = Field(
        default="",
        max_length=160,
        description="Employer/company name extracted from headline/context or target_account.",
    )
    persona_rationale: str = Field(
        default="",
        max_length=300,
        description="1-sentence rationale on the buyer/persona or account-trigger fit.",
    )


class BatchItemEvaluation(SignalEvaluation):
    """Batched evaluation item tied back to its activity URN."""

    activity_urn: str = Field(
        ...,
        description="Exact URN of the evaluated signal item.",
    )


class BatchSignalEvaluation(BaseModel):
    """Stage 4 batched structured output from gemini-3.5-flash-lite."""

    evaluations: list[BatchItemEvaluation] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Unified Multi-Source Signal Transfer Model (MCP-Ready Collector Output)
# ---------------------------------------------------------------------------


class DiscoveredContact(BaseModel):
    name: str
    title: str
    linkedin_url: str
    company: Optional[str] = None
    location: Optional[str] = None
    persona_fit: Optional[str] = None
    snippet: Optional[str] = None
    enriched: bool = False


class RawSignalItem(BaseModel):
    """
    Unified Pydantic model returned by every pure-Python source collector
    (`sources/linkedin.py`, `sources/jobs.py`, `sources/news.py`,
    `sources/sec_edgar.py`, `sources/talks.py`, `sources/github.py`).
    """

    urn: str
    source: SignalSource = "linkedin"
    scope: SignalScope = "person"
    activity_type: ActivityType = "post"
    target_account: str = ""
    title: str = ""
    text: str
    parent_post_text: Optional[str] = None
    post_url: str
    published_at: Optional[str] = None
    matched_query: str = ""
    # Person-scoped metadata (blank for account-scoped triggers)
    contact_id: Optional[int] = None
    contact_name: str = ""
    contact_title: str = ""
    author_headline: str = ""
    author_company: str = ""
    author_location: str = ""
    linkedin_url: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


# Backward-compatible alias for existing tests and helpers
RawActivity = RawSignalItem


# ---------------------------------------------------------------------------
# REST API Request & Response Contracts
# ---------------------------------------------------------------------------


class ScanCreateRequest(BaseModel):
    pitch_or_pain: str = Field(
        ...,
        min_length=5,
        max_length=4000,
        description="Product pitch or buyer pain point to search signals against.",
    )
    account_name: Optional[str] = Field(
        default=None,
        max_length=200,
        description="Optional single target company name (merged into target_accounts for backward compatibility).",
    )
    account_domain: Optional[str] = Field(
        default=None,
        max_length=200,
        description="Optional company domain (e.g., 'flexport.com') for CRM/agent tagging.",
    )
    target_accounts: list[str] = Field(
        default_factory=list,
        max_length=50,
        description="Optional Book of Business (up to 50 company names, auto-batched in chunks of 5 for Apify). Leave empty for Market-Wide pain search.",
    )
    account_ids: list[int] = Field(
        default_factory=list,
        max_length=50,
        description="Optional durable Book of Business account IDs to research and update source coverage for.",
    )
    product_profile_id: Optional[int] = Field(
        default=None,
        description="Optional saved Product / Use-Case Profile ID linked to assessments created by this scan.",
    )
    territory_or_focus: Optional[str] = Field(
        default=None,
        max_length=200,
        description="Optional territory, region, or ICP focus (e.g., 'Texas' or 'Texas Retail & Logistics').",
    )
    sources: list[SignalSource] = Field(
        default_factory=lambda: ["linkedin", "jobs", "news_blogs"],
        min_length=1,
        description="Signal sources to collect from (default: linkedin + jobs + news_blogs).",
    )
    github_orgs: dict[str, str] = Field(
        default_factory=dict,
        description="Optional mapping of account name -> GitHub organization slug for github source.",
    )
    max_posts_per_query: int = Field(
        default=15,
        ge=5,
        le=50,
        description="Maximum LinkedIn posts to retrieve per generated pain search query (default: 15).",
    )
    include_comments: bool = Field(
        default=True,
        description="When true, also scrapes comments on matched LinkedIn posts.",
    )
    enrich_winners: bool = Field(
        default=False,
        description="When true, runs Apify profile scraper on high-confidence (>=0.75) LinkedIn winners to verify title, company, and location.",
    )
    max_contacts: Optional[int] = Field(
        default=None,
        ge=1,
        le=50,
        description="Deprecated legacy alias retained for backward compatibility with older clients.",
    )
    max_age_days: int = Field(
        default=90,
        ge=1,
        le=365,
        description="Maximum age in days for collected signals before filtering as stale (default: 90).",
    )
    reuse_within_hours: Optional[int] = Field(
        default=None,
        ge=1,
        le=720,
        description="Optional idempotency window in hours; returns an existing scan if the same scope+pitch+mode+sources ran recently.",
    )
    mock: bool = Field(
        default=True,
        description="When true, bypasses paid API calls using multi-source sample_run.json fixtures ($0 spend).",
    )

    @field_validator("pitch_or_pain")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned

    @field_validator("account_name", "territory_or_focus")
    @classmethod
    def strip_optional_text(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("sources")
    @classmethod
    def dedup_sources(cls, values: list[SignalSource]) -> list[SignalSource]:
        seen: set[str] = set()
        out: list[SignalSource] = []
        for s in values:
            if s not in seen:
                seen.add(s)
                out.append(s)
        return out or ["linkedin"]

    @field_validator("target_accounts")
    @classmethod
    def clean_target_accounts(cls, values: list[str]) -> list[str]:
        junk_only = {"llc", "inc", "inc.", "corp", "corp.", "ltd", "ltd.", "co", "co.", "lp", "llp"}
        seen: set[str] = set()
        cleaned: list[str] = []
        for raw in values:
            item = (raw or "").strip()
            item = re.sub(r"\.{2,}$", "", item).strip()
            item = re.sub(
                r",?\s+\b(llc|inc\.?|corp\.?|corporation|ltd\.?|limited|lp|llp)\b\.?$",
                "",
                item,
                flags=re.IGNORECASE,
            ).strip(" ,;")
            item = re.sub(r"\s*,\s*", " ", item).strip()
            item = re.sub(r"\s+", " ", item)
            if not item or item.lower() in junk_only:
                continue
            key = item.lower()
            if key not in seen:
                seen.add(key)
                cleaned.append(item)
        return cleaned[:50]

    @field_validator("account_domain")
    @classmethod
    def normalize_domain(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip().lower()
        for prefix in ("https://", "http://", "www."):
            if cleaned.startswith(prefix):
                cleaned = cleaned[len(prefix) :]
        cleaned = cleaned.split("/")[0].strip()
        return cleaned or None

    def resolved_target_accounts(self) -> list[str]:
        seen: set[str] = set()
        merged: list[str] = []
        candidates = [*self.target_accounts]
        if self.account_name:
            candidates.insert(0, self.account_name)
        for item in candidates:
            clean = item.strip()
            if not clean:
                continue
            key = clean.lower()
            if key not in seen:
                seen.add(key)
                merged.append(clean)
        return merged[:50]

    def resolved_display_account_name(self) -> str:
        accounts = self.resolved_target_accounts()
        if len(accounts) == 1:
            return accounts[0]
        if len(accounts) > 1:
            if self.territory_or_focus:
                return f"{self.territory_or_focus} ({len(accounts)} accounts)"
            return f"Book of Business ({len(accounts)} accounts)"
        if self.territory_or_focus:
            return f"Market-Wide · {self.territory_or_focus}"
        return "Market-Wide"

    def normalized_request_payload(self, scoring_version: str = "v2") -> dict[str, Any]:
        """Returns the complete canonical scan request persisted for reproducibility and retry."""
        normalized_orgs = {
            k.strip().lower(): v.strip().lower()
            for k, v in sorted((self.github_orgs or {}).items())
            if k and k.strip() and v and v.strip()
        }
        return {
            "mode": "mock" if self.mock else "live",
            "pitch_or_pain": re.sub(r"\s+", " ", self.pitch_or_pain.strip()),
            "account_name": self.account_name,
            "account_domain": self.account_domain,
            "target_accounts": self.resolved_target_accounts(),
            "territory_or_focus": self.territory_or_focus,
            "sources": list(self.sources),
            "github_orgs": normalized_orgs,
            "max_posts_per_query": self.max_posts_per_query,
            "include_comments": self.include_comments,
            "enrich_winners": self.enrich_winners,
            "max_age_days": self.max_age_days,
            "scoring_version": scoring_version,
        }

    def compute_fingerprint(self, scoring_version: str = "v2") -> str:
        """
        Deterministic SHA-256 fingerprint covering every behavior-changing option
        so cache reuse never silently serves incompatible results.
        """
        payload = self.normalized_request_payload(scoring_version=scoring_version)
        canonical = {
            "mode": payload["mode"],
            "pitch_or_pain": payload["pitch_or_pain"],
            "account_domain": (payload["account_domain"] or "").lower(),
            "target_accounts": sorted(a.lower() for a in payload["target_accounts"]),
            "territory_or_focus": (payload["territory_or_focus"] or "").lower(),
            "sources": sorted(payload["sources"]),
            "github_orgs": payload["github_orgs"],
            "max_posts_per_query": int(payload["max_posts_per_query"]),
            "include_comments": bool(payload["include_comments"]),
            "enrich_winners": bool(payload["enrich_winners"]),
            "max_age_days": int(payload["max_age_days"]),
            "scoring_version": str(payload["scoring_version"]),
        }
        encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


class ContactResponse(BaseModel):
    id: int
    scan_id: int
    name: str
    title: str
    company: Optional[str] = None
    location: Optional[str] = None
    persona_fit: Optional[str] = None
    linkedin_url: str
    snippet: Optional[str] = None
    enriched: bool = False
    last_checked_at: Optional[str] = None


class SignalResponse(BaseModel):
    id: int
    scan_id: int
    account_name: str
    account_domain: Optional[str] = None
    source: SignalSource = "linkedin"
    scope: SignalScope = "person"
    item_title: Optional[str] = None
    contact_id: int = 0
    contact_name: str = ""
    contact_title: str = ""
    contact_company: Optional[str] = None
    contact_location: Optional[str] = None
    contact_linkedin_url: str = ""
    author_role_fit: AuthorRoleFit = "Unknown"
    persona_rationale: str = ""
    activity_urn: str
    activity_type: ActivityType
    activity_text: str
    parent_post_text: Optional[str] = None
    post_url: str
    published_at: Optional[str] = None
    is_relevant: bool
    confidence: float
    signal_type: str
    reasoning: str = ""
    evidence_quote: str
    quote_verified: bool = True
    suggested_angle: str
    linkedin_note: str = ""
    agent_notes: Optional[str] = None
    dismiss_reason: Optional[str] = None
    scoring_version: str = "v2"
    status: SignalStatus
    created_at: str


class ScanSummaryResponse(BaseModel):
    id: int
    account_name: str
    account_domain: Optional[str] = None
    target_accounts: list[str] = Field(default_factory=list)
    territory_or_focus: Optional[str] = None
    enabled_sources: list[SignalSource] = Field(default_factory=lambda: ["linkedin"])
    pitch_or_pain: str
    search_queries: list[str] = Field(default_factory=list)
    target_titles: list[str] = Field(default_factory=list)
    pain_indicators: list[str] = Field(default_factory=list)
    enrich_winners: bool = False
    mode: ScanMode
    status: ScanStatus
    current_step: str
    step_detail: Optional[str] = None
    stats: dict[str, Any] = Field(default_factory=dict)
    error_message: Optional[str] = None
    request_payload: dict[str, Any] = Field(default_factory=dict)
    request_fingerprint: Optional[str] = None
    scoring_version: str = "v2"
    started_at: Optional[str] = None
    updated_at: Optional[str] = None
    heartbeat_at: Optional[str] = None
    completed_at: Optional[str] = None
    cancel_requested: bool = False
    retry_count: int = 0
    max_retries: int = 3
    provider_runs: dict[str, Any] = Field(default_factory=dict)
    cost_estimate_usd: float = 0.0
    created_at: str
    reused_existing: bool = False


class ScanDetailResponse(ScanSummaryResponse):
    contacts: list[ContactResponse] = Field(default_factory=list)
    top_signals: list[SignalResponse] = Field(default_factory=list)


class ScanRetryRequest(BaseModel):
    sources: Optional[list[SignalSource]] = Field(
        default=None,
        description="Specific sources to retry. When omitted, automatically retries all failed, skipped, or incomplete sources on the scan.",
    )
    max_posts_per_query: Optional[int] = Field(default=None, ge=5, le=50)
    max_age_days: Optional[int] = Field(default=None, ge=1, le=365)
    include_comments: Optional[bool] = Field(default=None)
    github_orgs: Optional[dict[str, str]] = Field(default=None)


class SignalPageResponse(BaseModel):
    items: list[SignalResponse] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0
    has_more: bool = False
    status_counts: dict[str, int] = Field(default_factory=dict)
    source_counts: dict[str, int] = Field(default_factory=dict)


class SignalPatchRequest(BaseModel):
    status: Optional[SignalStatus] = Field(
        default=None,
        description="Updated workflow status ('new', 'queued', 'reviewed', 'actioned', 'dismissed').",
    )
    agent_notes: Optional[str] = Field(
        default=None,
        max_length=4000,
        description="Optional agent or rep enrichment notes (CRM ID, verified email, sequence status).",
    )
    dismiss_reason: Optional[DismissReason] = Field(
        default=None,
        description="Optional structured negative-example reason when dismissing a signal.",
    )


class HealthResponse(BaseModel):
    status: str = "ok"
    has_gemini_key: bool
    has_apify_token: bool
    has_serper_key: bool = False
    has_sec_user_agent: bool = True
    has_github_token: bool = False
    available_sources: dict[str, bool] = Field(default_factory=dict)
    live_ready: bool
    live_scans_today: int
    max_daily_live_scans: int
    remaining_live_scans_today: int
    interrupted_scans_count: int = 0
    daily_estimated_spend_usd: float = 0.0
    max_daily_spend_usd: float = 25.0
    remaining_daily_spend_usd: float = 25.0


# ---------------------------------------------------------------------------
# Phase 2: Persistent Book of Business, CSV Import & Product Profiles
# ---------------------------------------------------------------------------

AccountMatchStatus = Literal["resolved", "ambiguous", "unverified"]
CoverageStatus = Literal[
    "pending", "running", "succeeded", "empty", "failed", "skipped", "unavailable"
]


class KnownTechnology(BaseModel):
    name: str
    category: Optional[str] = None
    source: str = "manual"
    verified_at: Optional[str] = None


class SourceCoverageResponse(BaseModel):
    source: str
    status: CoverageStatus = "pending"
    last_scan_id: Optional[int] = None
    last_researched_at: Optional[str] = None
    last_signal_at: Optional[str] = None
    items_found: int = 0
    last_error: Optional[str] = None
    warnings: list[str] = Field(default_factory=list)


class AccountCreateRequest(BaseModel):
    canonical_name: str = Field(..., min_length=1, max_length=200)
    original_name: Optional[str] = Field(default=None, max_length=200)
    crm_id: Optional[str] = Field(default=None, max_length=120)
    domain: Optional[str] = Field(default=None, max_length=200)
    source_identifiers: dict[str, str] = Field(default_factory=dict)
    parent_account_id: Optional[int] = None
    industry: Optional[str] = Field(default=None, max_length=160)
    company_size: Optional[str] = Field(default=None, max_length=120)
    geography: Optional[str] = Field(default=None, max_length=200)
    business_context: Optional[str] = Field(default=None, max_length=4000)
    known_technologies: list[KnownTechnology | str] = Field(default_factory=list)
    owner: Optional[str] = Field(default=None, max_length=160)
    territory: Optional[str] = Field(default=None, max_length=160)
    notes: Optional[str] = Field(default=None, max_length=4000)
    existing_relationships: Optional[str] = Field(default=None, max_length=2000)
    opportunity_context: Optional[str] = Field(default=None, max_length=2000)
    match_status: AccountMatchStatus = "resolved"
    ambiguity_notes: Optional[str] = Field(default=None, max_length=1000)


class AccountPatchRequest(BaseModel):
    canonical_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    original_name: Optional[str] = Field(default=None, max_length=200)
    crm_id: Optional[str] = Field(default=None, max_length=120)
    domain: Optional[str] = Field(default=None, max_length=200)
    source_identifiers: Optional[dict[str, Optional[str]]] = None
    parent_account_id: Optional[int] = None
    industry: Optional[str] = Field(default=None, max_length=160)
    company_size: Optional[str] = Field(default=None, max_length=120)
    geography: Optional[str] = Field(default=None, max_length=200)
    business_context: Optional[str] = Field(default=None, max_length=4000)
    known_technologies: Optional[list[KnownTechnology | str]] = None
    owner: Optional[str] = Field(default=None, max_length=160)
    territory: Optional[str] = Field(default=None, max_length=160)
    notes: Optional[str] = Field(default=None, max_length=4000)
    existing_relationships: Optional[str] = Field(default=None, max_length=2000)
    opportunity_context: Optional[str] = Field(default=None, max_length=2000)
    match_status: Optional[AccountMatchStatus] = None
    ambiguity_notes: Optional[str] = Field(default=None, max_length=1000)


class AccountResponse(BaseModel):
    id: int
    account_uid: str
    crm_id: Optional[str] = None
    original_name: str
    canonical_name: str
    domain: Optional[str] = None
    source_identifiers: dict[str, str] = Field(default_factory=dict)
    parent_account_id: Optional[int] = None
    parent_account_name: Optional[str] = None
    subsidiary_count: int = 0
    industry: Optional[str] = None
    company_size: Optional[str] = None
    geography: Optional[str] = None
    business_context: Optional[str] = None
    known_technologies: list[dict[str, Any]] = Field(default_factory=list)
    owner: Optional[str] = None
    territory: Optional[str] = None
    notes: Optional[str] = None
    existing_relationships: Optional[str] = None
    opportunity_context: Optional[str] = None
    match_status: AccountMatchStatus = "resolved"
    ambiguity_notes: Optional[str] = None
    coverage: dict[str, SourceCoverageResponse] = Field(default_factory=dict)
    last_researched_at: Optional[str] = None
    latest_signal_at: Optional[str] = None
    signal_count: int = 0
    evidence_count: int = 0
    people_count: int = 0
    created_at: str
    updated_at: str


class AccountListResponse(BaseModel):
    items: list[AccountResponse] = Field(default_factory=list)
    total: int = 0
    limit: int = 100
    offset: int = 0
    has_more: bool = False


class CsvImportPreviewRequest(BaseModel):
    csv_text: str = Field(..., min_length=1)
    column_mapping: Optional[dict[str, str]] = None


class CsvImportResolution(BaseModel):
    action: Literal["create_new", "update_existing", "skip"]
    target_account_id: Optional[int] = None


class CsvImportCommitRequest(BaseModel):
    csv_text: str = Field(..., min_length=1)
    column_mapping: Optional[dict[str, str]] = None
    resolutions: dict[str, CsvImportResolution] = Field(default_factory=dict)


class ProductProfileCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=160)
    pitch_or_pain: str = Field(..., min_length=5, max_length=4000)
    target_problems: list[str] = Field(default_factory=list)
    target_personas: list[str] = Field(default_factory=list)
    customer_examples: list[str] = Field(default_factory=list)
    approved_proof_points: list[str] = Field(default_factory=list)
    differentiators: list[str] = Field(default_factory=list)
    implementation_constraints: list[str] = Field(default_factory=list)
    disqualifiers: list[str] = Field(default_factory=list)


class ProductProfilePatchRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=160)
    pitch_or_pain: Optional[str] = Field(default=None, min_length=5, max_length=4000)
    target_problems: Optional[list[str]] = None
    target_personas: Optional[list[str]] = None
    customer_examples: Optional[list[str]] = None
    approved_proof_points: Optional[list[str]] = None
    differentiators: Optional[list[str]] = None
    implementation_constraints: Optional[list[str]] = None
    disqualifiers: Optional[list[str]] = None


class ProductProfileResponse(BaseModel):
    id: int
    name: str
    pitch_or_pain: str
    target_problems: list[str] = Field(default_factory=list)
    target_personas: list[str] = Field(default_factory=list)
    customer_examples: list[str] = Field(default_factory=list)
    approved_proof_points: list[str] = Field(default_factory=list)
    differentiators: list[str] = Field(default_factory=list)
    implementation_constraints: list[str] = Field(default_factory=list)
    disqualifiers: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str


# ---------------------------------------------------------------------------
# Phase 4: Buying Committee Discovery & Stakeholder Models
# ---------------------------------------------------------------------------

BuyingCommitteeRole = Literal[
    "functional_owner",
    "potential_champion",
    "economic_buyer",
    "technical_evaluator",
    "other_stakeholder",
]
EvidenceRelationship = Literal[
    "expressed_pain",
    "likely_owner",
    "relationship_route",
    "unknown",
]
ContactVerificationStatus = Literal[
    "verified",
    "sourced_unverified",
    "inferred",
    "unverified",
]


class ContactDetailItem(BaseModel):
    type: Literal["linkedin", "email", "website", "other"] = "linkedin"
    value: str
    source: str
    verification_status: ContactVerificationStatus = "unverified"
    verified_at: Optional[str] = None


class BuyingCommitteeDiscoverRequest(BaseModel):
    product_profile_id: Optional[int] = Field(
        default=None,
        description="Optional Product / Use-Case Profile ID to guide target personas and role queries.",
    )
    roles: list[BuyingCommitteeRole] = Field(
        default_factory=lambda: [
            "functional_owner",
            "potential_champion",
            "economic_buyer",
            "technical_evaluator",
        ],
        min_length=1,
        max_length=5,
        description="Buying committee roles to research for this account.",
    )
    mock: bool = Field(
        default=True,
        description="When true, uses deterministic zero-spend mock stakeholder fixtures (zero external calls).",
    )
    verify_affiliation: bool = Field(
        default=False,
        description="When true in live mode and APIFY_API_TOKEN is configured, verifies current company affiliation via LinkedIn profile scraper.",
    )
    max_stakeholders: int = Field(
        default=4,
        ge=1,
        le=10,
        description="Maximum newly discovered stakeholders to persist in this run.",
    )
    max_budget_usd: float = Field(
        default=0.25,
        ge=0.0,
        le=10.0,
        description="Hard estimated USD spend cap for this discovery run.",
    )
    depth: Literal["light", "standard", "deep"] = Field(
        default="standard",
        description="Research depth controlling query fan-out within the budget cap.",
    )


class ManualStakeholderCreateRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=160)
    title: str = Field(..., min_length=2, max_length=160)
    buying_role: Optional[BuyingCommitteeRole] = None
    evidence_relationship: EvidenceRelationship = "relationship_route"
    linkedin_url: Optional[str] = Field(default=None, max_length=400)
    email: Optional[str] = Field(default=None, max_length=200)
    email_verification_status: ContactVerificationStatus = "unverified"
    affiliation_verification_status: ContactVerificationStatus = "verified"
    location: Optional[str] = Field(default=None, max_length=160)
    identity_source: str = Field(default="manual_crm", max_length=300)
    intro_route_notes: Optional[str] = Field(default=None, max_length=1000)
    uncertainty_notes: Optional[str] = Field(default=None, max_length=1000)


class BatchBuyingCommitteeDiscoverRequest(BaseModel):
    product_profile_id: Optional[int] = None
    top_n: int = Field(default=3, ge=1, le=10)
    mock: bool = True
    verify_affiliation: bool = False
    max_stakeholders_per_account: int = Field(default=3, ge=1, le=8)
    max_budget_usd: float = Field(default=0.50, ge=0.0, le=10.0)
    only_recommended: bool = True
