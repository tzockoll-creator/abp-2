"""Shared normalization helpers for all signal source collectors and filters."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Optional, Tuple
from urllib.parse import urlparse

LINKEDIN_PROFILE_RE = re.compile(r"^/in/([A-Za-z0-9\-_%]+?)/?$")
LINKEDIN_MEMBER_ID_PREFIXES = ("ACoAA", "ACwAA")

COMPANY_NOISE_WORDS = {
    "inc",
    "incorporated",
    "llc",
    "ltd",
    "limited",
    "corp",
    "corporation",
    "co",
    "company",
    "holdings",
    "group",
    "services",
    "solutions",
    "technologies",
    "technology",
    "health",
    "healthcare",
    "outdoors",
    "brands",
    "supply",
    "market",
    "international",
    "global",
    "usa",
    "us",
    "the",
    "and",
    "of",
}


def canonicalize_linkedin_url(raw_url: str) -> Optional[str]:
    """
    Normalizes regional/mobile LinkedIn profile URLs to https://www.linkedin.com/in/<slug>.
    Returns None for company pages, posts, or non-profile URLs.
    Preserves case on opaque member IDs (ACoAA.../ACwAA...).
    """
    if not raw_url:
        return None
    try:
        parsed = urlparse(raw_url.strip())
    except ValueError:
        return None

    host = (parsed.netloc or "").lower()
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        return None

    match = LINKEDIN_PROFILE_RE.match(parsed.path or "")
    if not match:
        return None

    raw_slug = match.group(1).strip("/")
    if not raw_slug:
        return None
    slug = raw_slug if raw_slug.startswith(LINKEDIN_MEMBER_ID_PREFIXES) else raw_slug.lower()
    return f"https://www.linkedin.com/in/{slug}"


def parse_iso_datetime(value: Any) -> Optional[datetime]:
    """Parses ISO-8601 strings, HarvestAPI date dicts, RFC/common date strings, or epoch timestamps."""
    if value is None:
        return None
    if isinstance(value, dict):
        return parse_iso_datetime(
            value.get("date")
            or value.get("iso")
            or value.get("timestamp")
            or value.get("postedAtIso")
        )
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (ValueError, OSError):
            return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.isdigit():
            return parse_iso_datetime(int(raw))
        normalized = raw.replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(normalized)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d", "%b %d, %Y", "%B %d, %Y"):
            try:
                return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


def make_stable_urn(prefix: str, *parts: str) -> str:
    joined = "|".join((p or "").strip().lower() for p in parts)
    digest = hashlib.sha1(joined.encode("utf-8")).hexdigest()[:16]
    return f"urn:sw:{prefix}:{digest}"


def normalize_company_slug(name: str) -> str:
    cleaned = (name or "").strip().lower()
    cleaned = cleaned.replace("&", " and ")
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def company_core_tokens(name: str) -> list[str]:
    slug = normalize_company_slug(name)
    if not slug:
        return []
    tokens = [t for t in slug.split() if t]
    core = [t for t in tokens if t not in COMPANY_NOISE_WORDS]
    return core or tokens


def company_matches_target(candidate_text: str, target_account: str) -> bool:
    """
    Fuzzy company matcher that handles legal suffixes, '&' vs 'and', abbreviations
    ('AT&T' <-> 'ATT'), and brand shorthands ('Alkami' <-> 'Alkami Technology',
    'Academy Sports' <-> 'Academy Sports + Outdoors') while rejecting unrelated companies.
    """
    if not candidate_text or not target_account:
        return False

    cand_raw = candidate_text.strip().lower()
    targ_raw = target_account.strip().lower()

    # Exact or direct alphanumeric-compressed match (handles AT&T <-> ATT, E2open <-> e2open)
    cand_compact = re.sub(r"[^a-z0-9]", "", cand_raw)
    targ_compact = re.sub(r"[^a-z0-9]", "", targ_raw)
    if targ_compact and len(targ_compact) >= 3:
        if cand_compact == targ_compact:
            return True
        # Word-bounded raw match (handles "AT&T" inside "Lead Engineer at AT&T")
        if re.search(rf"(?<![a-z0-9]){re.escape(targ_raw)}(?![a-z0-9])", cand_raw):
            return True
        if targ_raw == "at&t" and re.search(r"(?<![a-z0-9])(at&t|at\s*&\s*t|att)(?![a-z0-9])", cand_raw):
            return True

    cand_slug = normalize_company_slug(candidate_text)
    targ_slug = normalize_company_slug(target_account)
    if not cand_slug or not targ_slug:
        return False

    if targ_slug == cand_slug:
        return True
    if len(targ_slug) >= 4 and re.search(rf"\b{re.escape(targ_slug)}\b", cand_slug):
        return True

    targ_core = company_core_tokens(target_account)
    cand_core = company_core_tokens(candidate_text)
    if not targ_core or not cand_core:
        return False

    # Single distinctive core token (e.g. "Alkami", "Christus", "E2open", "JCPenney", "Catalyst")
    if len(targ_core) == 1:
        tok = targ_core[0]
        if len(tok) >= 4 and tok in cand_core:
            return True
        return False

    # Multi-word company (e.g., "Academy Sports + Outdoors", "Keurig Dr Pepper", "Baylor Scott & White")
    # Match if all core tokens appear OR if the first 2 distinctive tokens appear together
    cand_set = set(cand_core)
    if all(t in cand_set for t in targ_core):
        return True
    if len(targ_core) >= 2 and targ_core[0] in cand_set and targ_core[1] in cand_set:
        return True
    # Also allow reversed containment when candidate is a crisp employer name ("Alkami" vs "Alkami Technology")
    if len(cand_core) == 1 and len(cand_core[0]) >= 5 and cand_core[0] == targ_core[0]:
        return True
    return False


def extract_title_company_hint(headline: str) -> Tuple[str, str]:
    """
    Pulls an initial (title, company) hint from LinkedIn headlines such as:
    - 'VP of Supply Chain at Academy Sports | Logistics'
    - 'Principal Data Architect @ H-E-B • Cloud'
    - 'IT Director, Academy Sports + Outdoors'
    - 'Director, Data Products | Academy Sports + Outdoors'
    """
    cleaned = (headline or "").strip()
    if not cleaned:
        return "LinkedIn Member", ""

    segments = [s.strip() for s in re.split(r"\s*[|•]\s*", cleaned) if s.strip()]
    primary = segments[0] if segments else cleaned

    at_match = re.match(r"^(.+?)\s+(?:at|@)\s+(.+)$", primary, flags=re.IGNORECASE)
    if at_match:
        title = at_match.group(1).strip(" -–,")
        company = at_match.group(2).strip(" -–,")
        return (title or primary)[:120], company[:120]

    # Check "Title, Company" when there is a single comma and right side looks like a company/org
    if "," in primary:
        parts = [p.strip() for p in primary.split(",", 1)]
        if len(parts) == 2 and parts[0] and parts[1]:
            role_words = ("director", "vp", "vice president", "manager", "engineer", "architect", "cio", "cto", "cdo", "head", "lead", "officer", "controller", "analyst")
            if any(rw in parts[0].lower() for rw in role_words) and not any(
                rw in parts[1].lower() for rw in ("data products", "engineering", "operations", "marketing", "finance", "architecture")
            ):
                return parts[0][:120], parts[1][:120]

    # Check second pipe segment if it looks like an employer name ("Director, Data Products | Academy Sports + Outdoors")
    if len(segments) >= 2:
        second = segments[1]
        if (
            len(second.split()) <= 5
            and not any(
                w in second.lower()
                for w in ("helping", "ai", "cloud", "data", "devops", "platform", "leadership", "advisor", "speaker", "author", "cpa", "mba", "pmp")
            )
        ):
            return primary[:120], second[:120]

    return (primary or cleaned)[:120], ""
