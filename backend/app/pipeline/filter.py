"""Stage 3: Deterministic Precision & Pre-Filter Gate.

Executes BEFORE any Gemini call:
1. URN deduplication (existing DB + intra-batch)
2. Recency cutoff (`max_age_days`)
3. <10 word & social/RSVP/thank-you/event-fluff gate
4. Vendor / lead-magnet pitch gate
5. Strict target-company gate for scoped Book-of-Business person signals
6. Negative persona gate (dropping sales reps, recruiters, HR, retail field roles)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.config import DEFAULT_MAX_AGE_DAYS
from app.schemas import RawSignalItem
from app.sources.utils import company_matches_target, parse_iso_datetime

MIN_WORD_COUNT = 10

# Boilerplate social pleasantries, RSVPs, event thank-yous & hiring shoutouts
BOILERPLATE_REGEXES = [
    re.compile(r"^\s*(huge\s+|big\s+|massive\s+|warm\s+)?congrat(ulation)?s\b", re.IGNORECASE),
    re.compile(r"^\s*(great|awesome|fantastic|wonderful|love\s+this|insightful)\s+(post|share|read|article)\b", re.IGNORECASE),
    re.compile(r"\bthanks?\s+(so\s+much\s+)?for\s+sharing\b", re.IGNORECASE),
    re.compile(r"^\s*thank\s+you\s+for\s+sharing\b", re.IGNORECASE),
    re.compile(r"\bthank\s+you\s+[\w\s.'-]{1,45}\s+for\s+(organis|organiz|host|invit|shar)", re.IGNORECASE),
    re.compile(r"^\s*following(\s+this|\s+for\s+updates|\s+for\s+visibility|\s+closely)?[\s.!]*$", re.IGNORECASE),
    re.compile(r"\bcommenting\s+for\s+(better\s+)?reach\b", re.IGNORECASE),
    re.compile(r"^\s*cfbr[\s.!]*$", re.IGNORECASE),
    re.compile(r"\bwell\s+deserved\b", re.IGNORECASE),
    re.compile(r"\bhappy\s+(work\s+)?anniversary\b", re.IGNORECASE),
    re.compile(r"\bexcited\s+to\s+see\s+what\s+you\s+(all\s+)?build\s+next\b", re.IGNORECASE),
    # Scan 9 throwaway RSVP / attendance / applause patterns
    re.compile(r"\b(will\s+miss\s+it|sorry\s+to\s+miss|can['’]?t\s+make\s+it)\b", re.IGNORECASE),
    re.compile(r"\bhave\s+a\s+great\s+(speech|talk|session|panel|conference|trip|event)\b", re.IGNORECASE),
    re.compile(r"\bglad\s+to\s+hear\s+you\s+had\s+a\s+great\s+experience\b", re.IGNORECASE),
    re.compile(r"\bamazing\s+initiative\b", re.IGNORECASE),
    re.compile(r"\bexcited\s+to\s+be\s+part\s+of\s+the\s+event\b", re.IGNORECASE),
    re.compile(r"\bexciting\s+to\s+be\s+part\s+of\s+the\s+event\b", re.IGNORECASE),
    re.compile(r"^\s*proud\s+of\s+our\s+teams?\s+for\s+another\s+strong\s+quarter\b", re.IGNORECASE),
    re.compile(r"^\s*(i\s+am|i['’]?m|we\s+are|we['’]?re)\s+hiring\s*[:!]", re.IGNORECASE),
]

# Throwaway comment check (reused as defensive guard in classifier.py too)
THROWAWAY_COMMENT_REGEXES = [
    re.compile(r"\b(will\s+miss\s+it|sorry\s+to\s+miss|due\s+to\s+a\s+business\s+trip)\b", re.IGNORECASE),
    re.compile(r"\bhave\s+a\s+great\s+(speech|talk|session|panel|conference|event)\b", re.IGNORECASE),
    re.compile(r"\bthank\s+you\s+[\w\s.'-]{1,45}\s+for\s+(organis|organiz|host|invit|shar)", re.IGNORECASE),
    re.compile(r"\bglad\s+to\s+hear\s+you\s+had\s+a\s+great\s+experience\b", re.IGNORECASE),
    re.compile(r"\bamazing\s+initiative\b.*\bthanks\s+to\b", re.IGNORECASE),
]

# Obvious LinkedIn lead-magnet & self-promotional vendor CTAs
VENDOR_CTA_REGEXES = [
    re.compile(r"\bcomment\s+[\"']?[a-z0-9]{2,20}[\"']?\s+(below\s+)?(and\s+i['’]?ll|to\s+get|for\s+the)\b", re.IGNORECASE),
    re.compile(r"\bdm\s+me\s+[\"']?[a-z0-9]{2,20}[\"']?\s+(for|to\s+get)\b", re.IGNORECASE),
    re.compile(r"\b(book|schedule)\s+a\s+(free\s+)?(demo|discovery\s+call|audit)\b", re.IGNORECASE),
    re.compile(r"\blink\s+in\s+(the\s+)?comments?\s+to\s+(download|grab|access|register|book)\b", re.IGNORECASE),
    re.compile(r"\bwe\s+help\s+[a-z0-9\s,&-]{3,50}\s+(automate|scale|cut|reduce|eliminate)\b", re.IGNORECASE),
]

VENDOR_HEADLINE_REGEXES = [
    re.compile(r"\bi\s+help\s+.+\s+(scale|automate|grow|save|cut|eliminate)\b", re.IGNORECASE),
    re.compile(r"\bhelping\s+.+\s+(scale|automate|grow|save|cut|eliminate)\b", re.IGNORECASE),
    re.compile(r"\b(lead\s+gen|growth|marketing|consulting)\s+agency\b", re.IGNORECASE),
]

# Default negative persona patterns (commercial / sales / recruiting / HR / field retail)
DEFAULT_NEGATIVE_PERSONA_REGEXES = [
    re.compile(
        r"\b(area\s+sales|in[\s-]home\s+sales|regional\s+sales|inside\s+sales|outside\s+sales|"
        r"enterprise\s+sales|sales\s+director|director\s+of\s+.*sales|sales\s+manager|"
        r"sales\s+enablement|sales\s+representative|account\s+executive|account\s+manager|"
        r"business\s+development\s+(rep|representative|manager|director)|territory\s+manager|"
        r"sdr|bdr|quota)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(recruiter|talent\s+acquisition|employee\s+experience|human\s+resources|"
        r"hr\s+business\s+partner|people\s+partner|people\s+ops|staffing\s+specialist)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(store\s+manager|branch\s+manager|retail\s+associate|"
        r"consulting\s*&\s*professional\s+services)\b",
        re.IGNORECASE,
    ),
]

# Substantive operational/buying keywords that rescue a long comment even if it starts politely
SUBSTANTIVE_RESCUE_TERMS = {
    "evaluating",
    "shortlist",
    "spreadsheet",
    "spreadsheets",
    "reconciliation",
    "manual",
    "manually",
    "automation",
    "automate",
    "bottleneck",
    "migration",
    "integrating",
    "integration",
    "vendor",
    "vendors",
    "erp",
    "netsuite",
    "sla",
    "exception",
    "exceptions",
    "procurement",
    "budget",
    "headcount",
    "workflow",
    "modernization",
    "architecture",
    "governance",
    "silos",
}


@dataclass
class FilterResult:
    deduped_for_storage: list[RawSignalItem]
    passed_for_scoring: list[RawSignalItem]
    duplicates_dropped: int
    stale_dropped: int
    noise_dropped: int
    vendors_dropped: int = 0
    off_target_dropped: int = 0
    persona_dropped: int = 0


def count_words(text: str) -> int:
    if not text:
        return 0
    return len(re.findall(r"[A-Za-z0-9']+", text))


def deduplicate_by_urn(
    items: list[RawSignalItem],
    existing_urns: Optional[set[str]] = None,
) -> tuple[list[RawSignalItem], int]:
    """
    Removes items whose URN already exists in `existing_urns` or appeared
    earlier in `items`. Must execute BEFORE any LLM call.
    """
    seen: set[str] = set(existing_urns or set())
    unique: list[RawSignalItem] = []
    dropped = 0

    for item in items:
        urn = item.urn.strip()
        if not urn or urn in seen:
            dropped += 1
            continue
        seen.add(urn)
        unique.append(item)

    return unique, dropped


def is_stale_activity(
    published_at: Optional[str],
    *,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    now: Optional[datetime] = None,
) -> bool:
    dt = parse_iso_datetime(published_at)
    if not dt:
        return False
    ref_now = now or datetime.now(timezone.utc)
    return (ref_now - dt) > timedelta(days=max_age_days)


def is_throwaway_comment(text: str) -> bool:
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    wc = count_words(cleaned)
    tokens = set(re.findall(r"[a-z0-9]+", cleaned.lower()))
    if wc >= 28 and len(tokens & SUBSTANTIVE_RESCUE_TERMS) >= 2:
        return False
    return any(p.search(cleaned) for p in THROWAWAY_COMMENT_REGEXES)


def is_boilerplate_or_short(text: str, *, min_words: int = MIN_WORD_COUNT) -> tuple[bool, str]:
    """
    Returns (is_noise, reason) if `text` has fewer than `min_words` words or is
    a generic LinkedIn pleasantry, RSVP, attendance note, or event thank-you.
    """
    cleaned = (text or "").strip()
    wc = count_words(cleaned)
    if wc < min_words:
        return True, "too_short"

    tokens = set(re.findall(r"[a-z0-9]+", cleaned.lower()))
    has_substance = wc >= 28 and len(tokens & SUBSTANTIVE_RESCUE_TERMS) >= 2
    if has_substance:
        return False, "ok"

    for pattern in BOILERPLATE_REGEXES:
        if pattern.search(cleaned):
            return True, "boilerplate"

    return False, "ok"


def is_vendor_pitch_or_lead_magnet(
    text: str,
    headline: str = "",
    exclude_vendor_terms: Optional[list[str]] = None,
) -> tuple[bool, str]:
    """
    Deterministically catches obvious LinkedIn lead-magnet posts and competing vendor
    sales pitches before burning Gemini classification tokens.
    """
    cleaned_text = (text or "").strip()
    cleaned_headline = (headline or "").strip()
    lower_text = cleaned_text.lower()
    lower_headline = cleaned_headline.lower()

    for pattern in VENDOR_CTA_REGEXES:
        if pattern.search(cleaned_text):
            return True, "vendor_cta"

    has_vendor_headline = any(p.search(cleaned_headline) for p in VENDOR_HEADLINE_REGEXES)
    if has_vendor_headline and any(
        promo in lower_text
        for promo in ("dm me", "book a", "our platform", "our clients", "check out our", "comment ")
    ):
        return True, "vendor_headline_promo"

    if exclude_vendor_terms:
        matched_exclude = [
            term.strip().lower()
            for term in exclude_vendor_terms
            if term and len(term.strip()) >= 4 and (
                term.strip().lower() in lower_headline or term.strip().lower() in lower_text
            )
        ]
        if matched_exclude and (has_vendor_headline or "demo" in lower_text or "dm me" in lower_text):
            return True, "excluded_vendor_term"

    return False, "ok"


def is_excluded_persona(
    title: str,
    headline: str = "",
    *,
    excluded_persona_keywords: Optional[list[str]] = None,
    ideal_personas: Optional[list[str]] = None,
) -> tuple[bool, str]:
    """
    Deterministically drops non-buyer commercial/support personas (sales reps,
    recruiters, HR, field retail) before Gemini unless the scan's ideal_personas
    explicitly target that function (e.g., selling a SalesTech tool to Sales Directors).
    """
    combined = f"{title or ''} {headline or ''}".strip()
    if not combined:
        return False, "ok"

    ideal_lower = " ".join(ideal_personas or []).lower()

    for pattern in DEFAULT_NEGATIVE_PERSONA_REGEXES:
        m = pattern.search(combined)
        if not m:
            continue
        matched_phrase = m.group(0).lower()
        # Do not drop sales/HR roles if the user's pitch explicitly targets them
        if "sales" in matched_phrase and ("sales" in ideal_lower or "revops" in ideal_lower or "revenue" in ideal_lower):
            continue
        if any(k in matched_phrase for k in ("hr", "human resources", "talent", "recruiter", "employee experience")):
            if any(k in ideal_lower for k in ("hr", "human resources", "people", "talent")):
                continue
        return True, f"negative_persona:{matched_phrase}"

    if excluded_persona_keywords:
        lower_combined = combined.lower()
        for kw in excluded_persona_keywords:
            clean_kw = (kw or "").strip().lower()
            if len(clean_kw) >= 3 and re.search(rf"\b{re.escape(clean_kw)}\b", lower_combined):
                if clean_kw not in ideal_lower:
                    return True, f"custom_excluded_persona:{clean_kw}"

    return False, "ok"


def matches_target_accounts(
    item: RawSignalItem,
    target_accounts: Optional[list[str]],
) -> tuple[bool, Optional[str]]:
    """
    Strict target-account gate for scoped Book-of-Business scans (`target_accounts` non-empty).
    - Account-scoped items (`jobs`, `news_blogs`, `sec_edgar`, `github`) were queried
      explicitly for `item.target_account` and pass with their canonical target account.
    - Person-scoped items (`linkedin` posts/comments, `talks`) MUST have a non-blank
      company or headline that matches one of `target_accounts`; blank `author_company`
      (with no target match in headline) and off-target commenters (e.g. Charles Schwab /
      IBM on an AT&T post) are dropped before Gemini.
    """
    if not target_accounts:
        return True, item.target_account or item.author_company or None

    if item.scope == "account":
        if item.target_account:
            for acct in target_accounts:
                if company_matches_target(item.target_account, acct):
                    return True, acct
        return True, item.target_account or target_accounts[0]

    # Person-scoped item in a scoped Book-of-Business scan
    company_field = (item.author_company or "").strip()
    headline_field = (item.author_headline or "").strip()
    target_hint = (item.target_account or "").strip()

    # For LinkedIn items, verify strictly against author_company / author_headline
    # (never blindly trust parent-post company for a commenter!)
    if item.source == "linkedin":
        if company_field:
            for acct in target_accounts:
                if company_matches_target(company_field, acct):
                    return True, acct
            # Explicit off-target employer (e.g., Charles Schwab, IBM, Community Choice Credit Union)
            return False, None

        # Blank author_company: allow ONLY if headline explicitly names one of the target accounts
        if headline_field:
            for acct in target_accounts:
                if company_matches_target(headline_field, acct):
                    return True, acct
        return False, None

    # Non-LinkedIn person-scoped sources (e.g. conference talks / YouTube tech talks)
    for candidate in (company_field, headline_field, target_hint):
        if not candidate:
            continue
        for acct in target_accounts:
            if company_matches_target(candidate, acct):
                return True, acct
    return False, None


def filter_activities(
    items: list[RawSignalItem],
    *,
    existing_urns: Optional[set[str]] = None,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    exclude_vendor_terms: Optional[list[str]] = None,
    target_accounts: Optional[list[str]] = None,
    excluded_persona_keywords: Optional[list[str]] = None,
    ideal_personas: Optional[list[str]] = None,
    now: Optional[datetime] = None,
) -> FilterResult:
    """
    Executes full deterministic pre-filtering BEFORE any LLM call:
    1. Deduplicates against `existing_urns` + intra-batch duplicates.
    2. Filters out stale items older than `max_age_days`.
    3. Enforces strict target-account match for scoped person signals (drops blank & off-target).
    4. Drops non-buyer commercial/support personas (sales reps, recruiters, HR).
    5. Drops items with < 10 words or boilerplate social/RSVP/event-thank-you fluff.
    6. Drops obvious self-promotional vendor pitches / lead-magnet posts.
    """
    deduped, duplicates_dropped = deduplicate_by_urn(items, existing_urns)
    passed: list[RawSignalItem] = []
    stale_dropped = 0
    noise_dropped = 0
    vendors_dropped = 0
    off_target_dropped = 0
    persona_dropped = 0

    for item in deduped:
        if is_stale_activity(item.published_at, max_age_days=max_age_days, now=now):
            stale_dropped += 1
            continue

        if target_accounts:
            matched, canonical_acct = matches_target_accounts(item, target_accounts)
            if not matched:
                off_target_dropped += 1
                continue
            if canonical_acct:
                if not item.target_account:
                    item.target_account = canonical_acct
                if item.scope == "person" and not item.author_company:
                    item.author_company = canonical_acct

        if item.scope == "person":
            excluded_p, _ = is_excluded_persona(
                item.contact_title,
                item.author_headline,
                excluded_persona_keywords=excluded_persona_keywords,
                ideal_personas=ideal_personas,
            )
            if excluded_p:
                persona_dropped += 1
                continue

        # Only apply social boilerplate/short-comment gate to social posts/comments
        if item.source == "linkedin":
            noisy, _ = is_boilerplate_or_short(item.text)
            if noisy:
                noise_dropped += 1
                continue

            is_vendor, _ = is_vendor_pitch_or_lead_magnet(
                item.text,
                item.author_headline or item.contact_title,
                exclude_vendor_terms=exclude_vendor_terms,
            )
            if is_vendor:
                vendors_dropped += 1
                continue
        else:
            if count_words(f"{item.title} {item.text}") < 6:
                noise_dropped += 1
                continue

        passed.append(item)

    return FilterResult(
        deduped_for_storage=deduped,
        passed_for_scoring=passed,
        duplicates_dropped=duplicates_dropped,
        stale_dropped=stale_dropped,
        noise_dropped=noise_dropped,
        vendors_dropped=vendors_dropped,
        off_target_dropped=off_target_dropped,
        persona_dropped=persona_dropped,
    )
