"""Phase 4: Pluggable Contact-Provider Adapters for Buying Committee Discovery.

Design & Safety Guarantees:
- Strictly anti-fabrication: NEVER invents people when search/providers return no
  supported candidates, and NEVER fabricates or guesses email patterns
  (e.g., `first.last@domain.com`).
- Every contact detail records exact `source`, `verification_status`, and `verified_at`.
- Bounded cost: live adapters strictly enforce `max_budget_usd` and report exact
  `provider_requests` and `estimated_cost_usd`.
- Pluggable protocol (`ContactProviderAdapter`): ships with `PublicWebStakeholderAdapter`
  (Serper public web search + optional Apify affiliation verification) and
  `MockStakeholderAdapter` ($0 deterministic fixtures), with a clean registry for
  future external providers (Apollo, People Data Labs, Clay, etc.).
"""

from __future__ import annotations

import hashlib
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

from app.config import get_settings
from app.db import utc_now_iso
from app.migrations import normalize_company_key
from app.pipeline.enricher import enrich_winner_profiles
from app.sources.serper_client import serper_query
from app.sources.utils import canonicalize_linkedin_url

logger = logging.getLogger("signal_watch.contacts_adapter")

SERPER_ESTIMATED_COST_PER_QUERY_USD = 0.002
APIFY_PROFILE_VERIFY_COST_PER_PROFILE_USD = 0.004

REQUIRED_BUYING_ROLES: tuple[str, ...] = (
    "functional_owner",
    "potential_champion",
    "economic_buyer",
    "technical_evaluator",
)

ROLE_LABELS: dict[str, str] = {
    "functional_owner": "Functional Owner",
    "potential_champion": "Potential Champion",
    "economic_buyer": "Economic Buyer",
    "technical_evaluator": "Technical Evaluator",
    "other_stakeholder": "Other Stakeholder",
}

ROLE_TITLE_QUERIES: dict[str, str] = {
    "economic_buyer": '("CFO" OR "Chief Financial Officer" OR "COO" OR "Chief Operating Officer" OR "CIO" OR "CTO" OR "SVP" OR "EVP")',
    "functional_owner": '("VP" OR "Vice President" OR "Head of" OR "VP Operations" OR "VP Supply Chain" OR "VP Finance" OR "VP Engineering")',
    "potential_champion": '("Director" OR "Senior Director" OR "Senior Manager" OR "Lead")',
    "technical_evaluator": '("Principal Architect" OR "Enterprise Architect" OR "Staff Engineer" OR "IT Director" OR "Head of Data" OR "Platform Lead")',
}

ECONOMIC_BUYER_RE = re.compile(
    r"\b(cfo|chief\s+financial|coo|chief\s+operating|cio|chief\s+information|cto|chief\s+technology|ceo|chief\s+executive|president|svp|evp|senior\s+vice\s+president|executive\s+vice\s+president)\b",
    re.IGNORECASE,
)
FUNCTIONAL_OWNER_RE = re.compile(
    r"\b(vp|vice\s+president|head\s+of|general\s+manager|controller|treasurer|chief\s+supply|chief\s+data|chief\s+revenue)\b",
    re.IGNORECASE,
)
TECHNICAL_EVALUATOR_RE = re.compile(
    r"\b(architect|principal\s+engineer|staff\s+engineer|platform\s+lead|data\s+engineering|infrastructure|devops|security|systems?\s+engineer|it\s+manager|erp\s+lead)\b",
    re.IGNORECASE,
)
POTENTIAL_CHAMPION_RE = re.compile(
    r"\b(director|senior\s+manager|sr\.?\s+manager|lead|manager|head\s+of\s+.*ops|program\s+manager|operations\s+lead)\b",
    re.IGNORECASE,
)

# Reject non-person webpage headings when parsing public search snippets
NON_PERSON_PHRASES = (
    "leadership",
    "executive team",
    "management team",
    "about us",
    "board of directors",
    "careers",
    "jobs",
    "newsroom",
    "press release",
    "investor relations",
    "contact us",
    "linkedin",
    "glassdoor",
    "indeed",
    "wikipedia",
    "bloomberg",
    "crunchbase",
    "annual report",
    "10-k",
)

SPARSE_MOCK_MARKERS = (
    "stealth",
    "obscure",
    "sparse",
    "no-contact",
    "nocontact",
    "unknown-org",
    "minimal",
    "ghost",
    "empty",
    "unindexed",
)


@dataclass
class ContactDetailCandidate:
    type: str  # linkedin | email | website | other
    value: str
    source: str
    verification_status: str = "unverified"  # verified | sourced_unverified | inferred | unverified
    verified_at: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "value": self.value,
            "source": self.source,
            "verification_status": self.verification_status,
            "verified_at": self.verified_at,
        }


@dataclass
class StakeholderCandidate:
    full_name: str
    title: str
    buying_role: str
    company_name: str
    linkedin_url: Optional[str] = None
    email: Optional[str] = None
    email_verification_status: str = "unverified"
    location: Optional[str] = None
    identity_sources: list[str] = field(default_factory=list)
    contact_details: list[ContactDetailCandidate] = field(default_factory=list)
    affiliation_verification_status: str = "inferred"
    verified_at: Optional[str] = None
    uncertainty_notes: Optional[str] = None
    evidence_relationship: str = "likely_owner"
    source_adapter: str = "public_web"
    intro_route_notes: Optional[str] = None


@dataclass
class AdapterDiscoveryResult:
    adapter_name: str
    candidates: list[StakeholderCandidate] = field(default_factory=list)
    provider_requests: int = 0
    estimated_cost_usd: float = 0.0
    warnings: list[str] = field(default_factory=list)


def classify_buying_role(
    title: str,
    target_personas: Optional[list[str]] = None,
) -> str:
    """Deterministically maps a stakeholder's title into a buying committee role."""
    clean = (title or "").strip()
    if not clean:
        return "other_stakeholder"

    if ECONOMIC_BUYER_RE.search(clean):
        return "economic_buyer"
    if TECHNICAL_EVALUATOR_RE.search(clean):
        return "technical_evaluator"
    if FUNCTIONAL_OWNER_RE.search(clean):
        return "functional_owner"
    if POTENTIAL_CHAMPION_RE.search(clean):
        return "potential_champion"

    # Fall back to product profile target personas if explicitly matched
    if target_personas:
        low_title = clean.lower()
        for persona in target_personas:
            p_tokens = [t for t in re.findall(r"[a-z]{3,}", str(persona).lower()) if t not in {"the", "and", "for"}]
            if p_tokens and sum(1 for t in p_tokens if t in low_title) >= min(2, len(p_tokens)):
                return "functional_owner"

    return "other_stakeholder"


def _looks_like_person_name(name: str, company_name: str) -> bool:
    clean = re.sub(r"\s+", " ", (name or "").strip())
    if not clean or len(clean) < 4 or len(clean) > 65:
        return False
    low = clean.lower()
    if any(bad in low for bad in NON_PERSON_PHRASES):
        return False
    comp_key = normalize_company_key(company_name)
    if comp_key and normalize_company_key(clean) == comp_key:
        return False
    if any(ch.isdigit() for ch in clean):
        return False
    parts = [p for p in re.split(r"\s+", clean) if p]
    if len(parts) < 2 or len(parts) > 4:
        return False
    # Each part should look like a capitalized name word or middle initial
    valid_parts = sum(1 for p in parts if re.match(r"^[A-Z][a-zA-Z'’.-]{0,24}$", p))
    return valid_parts >= 2


def _parse_serper_linkedin_or_bio_item(
    item: dict[str, Any],
    *,
    company_name: str,
    requested_role: str,
    target_personas: Optional[list[str]] = None,
) -> Optional[StakeholderCandidate]:
    """
    Extracts a conservative, non-fabricated StakeholderCandidate from a public
    Serper search item (LinkedIn profile snippet or company leadership page).
    """
    raw_title = str(item.get("title") or "").strip()
    snippet = str(item.get("snippet") or "").strip()
    link = str(item.get("link") or "").strip()
    if not raw_title or not link:
        return None

    # Clean trailing "| LinkedIn" or "- LinkedIn"
    cleaned_title = re.sub(r"\s*[\|\-–—]\s*LinkedIn\s*$", "", raw_title, flags=re.IGNORECASE).strip()
    segments = [s.strip() for s in re.split(r"\s+[\-–—\|]\s+", cleaned_title) if s.strip()]
    if not segments:
        return None

    name_part = segments[0]
    # Handle "Jane Doe, VP of Supply Chain" format
    title_part = ""
    if "," in name_part and len(segments) == 1:
        left, right = name_part.split(",", 1)
        name_part = left.strip()
        title_part = right.strip()
    elif len(segments) >= 2:
        title_part = segments[1]
        # Strip trailing "at Company" if present
        title_part = re.sub(r"\s+at\s+.+$", "", title_part, flags=re.IGNORECASE).strip()

    if not _looks_like_person_name(name_part, company_name):
        return None

    # Confirm the company name actually appears in the search title or snippet
    comp_key = normalize_company_key(company_name)
    combined_norm = normalize_company_key(f"{raw_title} {snippet}")
    comp_tokens = [t for t in comp_key.split() if len(t) >= 3]
    if comp_tokens and not all(t in combined_norm for t in comp_tokens[:2]):
        return None

    if not title_part:
        # Try pulling a title pattern from snippet conservatively
        m = re.search(
            r"\b((?:Chief|VP|Vice President|SVP|EVP|Head of|Senior Director|Director|Principal|Staff|Lead|Controller)[^.,;\n]{2,60})",
            snippet,
            re.IGNORECASE,
        )
        if m:
            title_part = m.group(1).strip()
    if not title_part or len(title_part) < 2:
        return None

    canon_li = canonicalize_linkedin_url(link) if "linkedin.com/in/" in link.lower() else None
    classified_role = classify_buying_role(title_part, target_personas)
    if classified_role == "other_stakeholder" and requested_role in ROLE_LABELS:
        classified_role = requested_role

    now = utc_now_iso()
    contact_details: list[ContactDetailCandidate] = []
    if canon_li:
        contact_details.append(
            ContactDetailCandidate(
                type="linkedin",
                value=canon_li,
                source=f"serper_public_search:{link}",
                verification_status="sourced_unverified",
                verified_at=now,
            )
        )
    else:
        contact_details.append(
            ContactDetailCandidate(
                type="website",
                value=link,
                source=f"serper_public_search:{link}",
                verification_status="sourced_unverified",
                verified_at=now,
            )
        )

    return StakeholderCandidate(
        full_name=name_part,
        title=title_part[:160],
        buying_role=classified_role,
        company_name=company_name,
        linkedin_url=canon_li,
        email=None,  # Never fabricate or pattern-guess emails
        email_verification_status="unverified",
        location=None,
        identity_sources=[link],
        contact_details=contact_details,
        affiliation_verification_status="inferred",
        verified_at=None,
        uncertainty_notes="Identified from public web search snippet; current affiliation not yet verified via profile check.",
        evidence_relationship="likely_owner",
        source_adapter="public_web",
    )


def _companies_match(expected_company: str, observed_company: str) -> bool:
    exp = normalize_company_key(expected_company)
    obs = normalize_company_key(observed_company)
    if not exp or not obs:
        return False
    if exp == obs or exp in obs or obs in exp:
        return True
    exp_tokens = {t for t in exp.split() if len(t) >= 3}
    obs_tokens = {t for t in obs.split() if len(t) >= 3}
    if not exp_tokens or not obs_tokens:
        return False
    overlap = len(exp_tokens & obs_tokens)
    return overlap >= max(1, min(len(exp_tokens), len(obs_tokens)) - 0)


class ContactProviderAdapter(ABC):
    """Pluggable contact/stakeholder research adapter protocol."""

    name: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        """Returns True when this adapter has the configuration needed to execute."""

    @abstractmethod
    async def discover_stakeholders(
        self,
        account: dict[str, Any],
        roles: list[str],
        *,
        product_profile: Optional[dict[str, Any]] = None,
        max_stakeholders: int = 4,
        max_budget_usd: float = 0.25,
        verify_affiliation: bool = False,
        depth: str = "standard",
    ) -> AdapterDiscoveryResult:
        """Researches buying-committee stakeholders for a durable account."""


class PublicWebStakeholderAdapter(ContactProviderAdapter):
    """
    Live public-source stakeholder adapter using Serper public search (LinkedIn profile
    snippets + company leadership pages) and optional Apify affiliation verification.
    """

    name = "public_web"

    def is_available(self) -> bool:
        return get_settings().has_serper_key

    async def discover_stakeholders(
        self,
        account: dict[str, Any],
        roles: list[str],
        *,
        product_profile: Optional[dict[str, Any]] = None,
        max_stakeholders: int = 4,
        max_budget_usd: float = 0.25,
        verify_affiliation: bool = False,
        depth: str = "standard",
    ) -> AdapterDiscoveryResult:
        settings = get_settings()
        warnings: list[str] = []
        if not settings.has_serper_key:
            return AdapterDiscoveryResult(
                adapter_name=self.name,
                candidates=[],
                provider_requests=0,
                estimated_cost_usd=0.0,
                warnings=["SERPER_API_KEY is not configured; public web stakeholder discovery skipped."],
            )

        company_name = str(account.get("canonical_name") or account.get("original_name") or "").strip()
        domain = str(account.get("domain") or "").strip()
        if not company_name:
            return AdapterDiscoveryResult(
                adapter_name=self.name,
                warnings=["Account canonical_name is blank; skipping public stakeholder search."],
            )

        target_personas = list((product_profile or {}).get("target_personas") or [])
        candidates_by_key: dict[str, StakeholderCandidate] = {}
        provider_requests = 0
        estimated_cost = 0.0

        # Build bounded query plan
        query_plan: list[tuple[str, str]] = []
        for role in roles:
            role_terms = ROLE_TITLE_QUERIES.get(role) or '("VP" OR "Director" OR "Head of")'
            query_plan.append((role, f'site:linkedin.com/in "{company_name}" {role_terms}'))
        if depth in ("standard", "deep") and domain:
            query_plan.append(("economic_buyer", f'site:{domain} ("leadership" OR "executive team" OR "management")'))
        if depth == "deep" and target_personas:
            persona_or = " OR ".join(f'"{p}"' for p in target_personas[:3])
            query_plan.append(("functional_owner", f'site:linkedin.com/in "{company_name}" ({persona_or})'))

        async with httpx.AsyncClient(timeout=20.0) as client:
            for role, query in query_plan:
                if len(candidates_by_key) >= max_stakeholders:
                    break
                if estimated_cost + SERPER_ESTIMATED_COST_PER_QUERY_USD > max_budget_usd + 1e-9:
                    warnings.append(
                        f"Reached max_budget_usd (${max_budget_usd:.3f}) cap after {provider_requests} query/queries; remaining queries skipped."
                    )
                    break

                try:
                    items = await serper_query(
                        client,
                        settings.serper_api_token if hasattr(settings, "serper_api_token") else settings.serper_api_key,
                        query,
                        endpoint="search",
                        num=6,
                    )
                    provider_requests += 1
                    estimated_cost = round(estimated_cost + SERPER_ESTIMATED_COST_PER_QUERY_USD, 4)
                except Exception as exc:
                    warnings.append(f"Public stakeholder query failed for {role}: {str(exc)[:180]}")
                    continue

                for item in items:
                    if len(candidates_by_key) >= max_stakeholders:
                        break
                    cand = _parse_serper_linkedin_or_bio_item(
                        item,
                        company_name=company_name,
                        requested_role=role,
                        target_personas=target_personas,
                    )
                    if not cand:
                        continue
                    dedup_key = (cand.linkedin_url or cand.full_name).lower()
                    if dedup_key not in candidates_by_key:
                        candidates_by_key[dedup_key] = cand

        candidates = list(candidates_by_key.values())[:max_stakeholders]

        # Optional live affiliation verification via Apify profile scraper
        if verify_affiliation and candidates:
            li_candidates = [c for c in candidates if c.linkedin_url]
            if not settings.has_apify_token:
                warnings.append(
                    "APIFY_API_TOKEN is not configured; skipped live affiliation verification (candidates remain 'inferred')."
                )
            elif li_candidates:
                needed_verify_cost = round(len(li_candidates) * APIFY_PROFILE_VERIFY_COST_PER_PROFILE_USD, 4)
                if estimated_cost + needed_verify_cost > max_budget_usd + 1e-9:
                    warnings.append(
                        f"Skipped Apify affiliation verification (${needed_verify_cost:.3f}) to stay within max_budget_usd (${max_budget_usd:.3f})."
                    )
                else:
                    try:
                        winner_payload = [
                            {
                                "linkedin_url": c.linkedin_url,
                                "title": c.title,
                                "company": c.company_name,
                                "location": c.location,
                            }
                            for c in li_candidates
                        ]
                        enriched_map, runs = await enrich_winner_profiles(
                            winner_payload,
                            mock=False,
                            max_profiles=len(li_candidates),
                        )
                        provider_requests += runs
                        estimated_cost = round(estimated_cost + needed_verify_cost, 4)
                        now = utc_now_iso()
                        for c in li_candidates:
                            key = (c.linkedin_url or "").lower()
                            info = enriched_map.get(key)
                            if not info:
                                c.affiliation_verification_status = "unverified"
                                c.uncertainty_notes = (
                                    "LinkedIn profile check returned no current employment record; verify affiliation manually."
                                )
                                continue
                            obs_company = str(info.get("company") or "").strip()
                            obs_title = str(info.get("title") or "").strip()
                            obs_loc = str(info.get("location") or "").strip()
                            if obs_title:
                                c.title = obs_title[:160]
                                c.buying_role = classify_buying_role(c.title, target_personas)
                            if obs_loc:
                                c.location = obs_loc[:160]

                            if obs_company and _companies_match(company_name, obs_company):
                                c.affiliation_verification_status = "verified"
                                c.verified_at = now
                                c.uncertainty_notes = None
                                if "apify_linkedin_profile_verified" not in c.identity_sources:
                                    c.identity_sources.append("apify_linkedin_profile_verified")
                                for cd in c.contact_details:
                                    if cd.type == "linkedin":
                                        cd.verification_status = "verified"
                                        cd.verified_at = now
                            else:
                                c.affiliation_verification_status = "unverified"
                                c.verified_at = now
                                c.uncertainty_notes = (
                                    f"Affiliation mismatch: LinkedIn profile shows current company '{obs_company or 'Unknown'}' "
                                    f"instead of '{company_name}'. Confirm employment before outreach."
                                )
                    except Exception as exc:
                        warnings.append(f"Live affiliation verification failed: {str(exc)[:180]}")

        return AdapterDiscoveryResult(
            adapter_name=self.name,
            candidates=candidates,
            provider_requests=provider_requests,
            estimated_cost_usd=estimated_cost,
            warnings=warnings,
        )


# Deterministic mock stakeholder templates (realistic, clearly labeled as mock public fixtures)
_MOCK_FIXTURE_PROFILES: list[tuple[str, str, str, str, str]] = [
    (
        "functional_owner",
        "VP of Supply Chain & Operations",
        "Elena Ramirez",
        "Austin, Texas, United States",
        "verified",
    ),
    (
        "potential_champion",
        "Senior Director of Logistics & Systems",
        "Marcus Vance",
        "Dallas, Texas, United States",
        "verified",
    ),
    (
        "economic_buyer",
        "Chief Financial Officer",
        "Catherine Brooks",
        "Houston, Texas, United States",
        "inferred",
    ),
    (
        "technical_evaluator",
        "Principal Enterprise Systems Architect",
        "Devon Patel",
        "Chicago, Illinois, United States",
        "inferred",
    ),
]


class MockStakeholderAdapter(ContactProviderAdapter):
    """
    Zero-spend deterministic stakeholder adapter for testing & offline evaluation.
    - Returns 0 candidates for designated sparse/obscure accounts so missing-role
      gaps are exercised cleanly without fabricating people.
    - Returns 2–3 supported `likely_owner` stakeholders for standard accounts (leaving
      `technical_evaluator` uncovered in `standard` depth so both discovered roles and
      explicit missing-role gaps are visible).
    - Never fabricates emails.
    """

    name = "mock_public_web"

    def is_available(self) -> bool:
        return True

    async def discover_stakeholders(
        self,
        account: dict[str, Any],
        roles: list[str],
        *,
        product_profile: Optional[dict[str, Any]] = None,
        max_stakeholders: int = 4,
        max_budget_usd: float = 0.25,
        verify_affiliation: bool = False,
        depth: str = "standard",
    ) -> AdapterDiscoveryResult:
        company_name = str(account.get("canonical_name") or account.get("original_name") or "").strip()
        low_name = company_name.lower()
        if any(marker in low_name for marker in SPARSE_MOCK_MARKERS):
            return AdapterDiscoveryResult(
                adapter_name=self.name,
                candidates=[],
                provider_requests=0,
                estimated_cost_usd=0.0,
                warnings=[
                    f"No supported public leadership or stakeholder records found for '{company_name}' (mock sparse fixture)."
                ],
            )

        domain = str(account.get("domain") or "").strip() or (
            re.sub(r"[^a-z0-9]", "", normalize_company_key(company_name)) + ".example.com"
        )
        slug_base = re.sub(r"[^a-z0-9]+", "-", normalize_company_key(company_name)).strip("-") or "account"
        acct_hash = hashlib.sha256(slug_base.encode("utf-8")).hexdigest()[:6]
        now = utc_now_iso()

        # In light/standard depth, intentionally surface up to 3 roles (omitting technical_evaluator
        # unless depth == 'deep') so research gaps remain realistic and visible.
        max_mock_roles = 2 if depth == "light" else 3 if depth == "standard" else 4
        limit = min(max_stakeholders, max_mock_roles)

        candidates: list[StakeholderCandidate] = []
        for role_key, base_title, person_name, location, default_verif in _MOCK_FIXTURE_PROFILES:
            if role_key not in roles:
                continue
            if len(candidates) >= limit:
                break

            person_slug = f"{person_name.lower().replace(' ', '-')}-{slug_base[:14]}-{acct_hash}"
            li_url = f"https://www.linkedin.com/in/{person_slug}"
            leadership_url = f"https://{domain}/about/leadership"
            aff_status = "verified" if (verify_affiliation or default_verif == "verified") else "inferred"
            uncertainty = (
                None
                if aff_status == "verified"
                else "Identified from public executive snippet; current affiliation not independently verified yet."
            )

            candidates.append(
                StakeholderCandidate(
                    full_name=person_name,
                    title=base_title,
                    buying_role=role_key,
                    company_name=company_name,
                    linkedin_url=li_url,
                    email=None,  # Strictly never fabricate email addresses
                    email_verification_status="unverified",
                    location=str(account.get("geography") or location),
                    identity_sources=[leadership_url, li_url],
                    contact_details=[
                        ContactDetailCandidate(
                            type="linkedin",
                            value=li_url,
                            source=f"mock_public_web:{leadership_url}",
                            verification_status="verified" if aff_status == "verified" else "sourced_unverified",
                            verified_at=now if aff_status == "verified" else None,
                        )
                    ],
                    affiliation_verification_status=aff_status,
                    verified_at=now if aff_status == "verified" else None,
                    uncertainty_notes=uncertainty,
                    evidence_relationship="likely_owner",
                    source_adapter=self.name,
                )
            )

        return AdapterDiscoveryResult(
            adapter_name=self.name,
            candidates=candidates,
            provider_requests=0,
            estimated_cost_usd=0.0,
            warnings=[],
        )


# Registry for optional third-party contact provider adapters (Apollo, PDL, Clay, etc.)
_EXTERNAL_ADAPTERS: list[ContactProviderAdapter] = []


def register_contact_adapter(adapter: ContactProviderAdapter) -> None:
    """Registers an optional external ContactProviderAdapter without duplicating by name."""
    global _EXTERNAL_ADAPTERS
    _EXTERNAL_ADAPTERS = [a for a in _EXTERNAL_ADAPTERS if a.name != adapter.name]
    _EXTERNAL_ADAPTERS.append(adapter)


def get_active_contact_adapters(*, mock: bool) -> list[ContactProviderAdapter]:
    """Returns the ordered list of adapters to run for mock or live stakeholder discovery."""
    if mock:
        return [MockStakeholderAdapter()]
    adapters: list[ContactProviderAdapter] = [PublicWebStakeholderAdapter()]
    for ext in _EXTERNAL_ADAPTERS:
        if ext.is_available():
            adapters.append(ext)
    return adapters
