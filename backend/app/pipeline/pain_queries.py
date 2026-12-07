"""Stage 1: Pain-First LinkedIn Search Query & ICP Plan Generation via Gemini."""

from __future__ import annotations

import asyncio
import re
from typing import Optional, Tuple

from google import genai
from google.genai import types

from app.config import GEMINI_MODEL, get_settings
from app.pipeline.gemini_client import ProgressCallback, call_gemini_with_retry
from app.schemas import PainQueryPlan

PAIN_QUERY_PROMPT_TEMPLATE = """You are an expert B2B Go-To-Market researcher specializing in LinkedIn Buying-Signal Discovery.

We run a PAIN-FIRST pipeline: instead of guessing job titles upfront, we search LinkedIn posts and comments for people actively talking about, venting about, or working on the operational pain our product solves, and THEN back into the authors' titles and companies.

Product Pitch / Buyer Pain Point:
{pitch_or_pain}

Scope Context:
- Target Accounts / Book of Business: {accounts_context}
- Territory / ICP Focus: {territory_context}

Query Specificity Guidance:
{specificity_guidance}

Generate a JSON object with:
1. `search_queries`: 3 to 5 concise, high-recall LinkedIn post search queries written in natural language that real operators, managers, and executives actually use on LinkedIn.
   - NEVER quote marketing copy from the pitch (like "AI bolted on" or "replace traditional SaaS") or long 4+ word exact phrases that return 0 posts.
   - NEVER append extra trailing AND words after an OR clause (e.g., avoid `"custom software" OR "legacy software" replacement` — instead write `"legacy software" OR "modernization"`).
   - Keep each query under 55 characters so LinkedIn search returns real posts.
   - Do NOT include company names inside `search_queries` (company filtering is handled separately via `authorsCompanies`).
2. `account_signal_keywords`: 3 to 5 crisp 1-2 word technical/pain keywords for querying ATS job boards, executive news, engineering blogs, SEC filings, and GitHub (e.g., `["AI", "modernization", "ERP", "data platform", "integration"]`).
3. `pain_indicators`: 3 to 5 specific operational symptoms, manual workarounds, or buying triggers to score posts/comments/filings against.
4. `ideal_personas`: 3 to 5 buyer/champion job title archetypes (e.g., "VP of Supply Chain", "Corporate Controller", "Director of Enterprise Architecture") used AFTER scoring to classify each author's buyer fit.
5. `exclude_vendor_terms`: 2 to 5 terms or phrases commonly used by competing vendors, agencies, or consultants pitching this exact space (used to filter out sellers masquerading as buyers).
6. `excluded_persona_keywords`: 3 to 6 job-title keywords representing NON-BUYERS for this pitch that should be dropped before scoring (e.g., `["sales director", "account executive", "recruiter", "employee experience", "store manager"]` when selling to IT/Engineering/Ops; omit sales terms if selling a Sales/RevOps product).
7. `resolved_companies`: If `Target Accounts / Book of Business` was provided (not Market-Wide), fuzzy-match and resolve EVERY provided company name to its exact, best-known **public LinkedIn Company Name**:
   - Fix typos (e.g. `"Alkami Techonology"` -> `"Alkami Technology"`).
   - Expand abbreviations & truncated CRM exports (e.g. `"ATT"` -> `"AT&T"`, `"Conifer Revenue Cycle So"` -> `"Conifer Health Solutions"`, `"Farm Bank Credit of Texas"` -> `"Farm Credit Bank of Texas"`).
   - Map legal/holding entity names to their well-known consumer/LinkedIn brand (e.g. `"Penney OpCo"` -> `"JCPenney"`, `"DPS Holdings"` -> `"Keurig Dr Pepper"`, `"Talen Energy Supply"` -> `"Talen Energy"`, `"Baylor Scott and White"` -> `"Baylor Scott & White Health"`, `"Academy"` -> `"Academy Sports + Outdoors"` if retail/Texas context applies).
   - NEVER include commas inside any resolved company name (replace commas with spaces).
   - Do NOT invent extra unrelated companies; if a name is already clean or unknown, return it cleaned without commas. If the scan is Market-Wide, return `[]`.
"""

DOMAIN_PRESETS: list[tuple[set[str], list[str], list[str], list[str], list[str]]] = [
    (
        {"supply", "freight", "logistics", "shipment", "warehouse", "3pl", "carrier", "fulfillment", "inventory"},
        [
            '"freight" ("spreadsheet" OR "manual")',
            '"shipment" ("exception" OR "visibility")',
            '"invoice reconciliation" OR "three-way match"',
            '"supply chain" ("evaluating" OR "automation")',
        ],
        [
            "Manual spreadsheet shipment tracking and portal hopping",
            "Late exception alerts and reactive customer escalations",
            "Three-way freight invoice and accessorial charge reconciliation",
            "Evaluating supply chain visibility or workflow automation tools",
        ],
        [
            "VP of Supply Chain",
            "Director of Logistics",
            "Corporate Controller",
            "Head of Operations",
            "Supply Chain Operations Manager",
        ],
        [
            "book a demo",
            "freight tech founder",
            "helping supply chain teams",
            "supply chain agency",
        ],
    ),
    (
        {"invoice", "billing", "ap", "ar", "reconciliation", "erp", "netsuite", "accounting", "finance", "close", "procurement"},
        [
            '"three-way match" OR "invoice reconciliation"',
            '"month-end close" ("manual" OR "spreadsheets")',
            '"NetSuite" OR "ERP" ("manual" OR "automation")',
            '"AP automation" ("evaluating" OR "shortlist")',
        ],
        [
            "Manual month-end reconciliation and PO matching in spreadsheets",
            "Scaling invoice volume outpacing finance headcount",
            "Legacy ERP integration bottlenecks and PDF entry",
            "Consolidating finance point tools with sub-30-day ROI",
        ],
        [
            "Corporate Controller",
            "VP of Finance",
            "Director of Accounting Operations",
            "Head of Financial Systems",
            "Procurement Manager",
        ],
        [
            "book a demo",
            "fractional CFO",
            "helping finance teams",
            "ERP implementation partner",
        ],
    ),
    (
        {"data", "pipeline", "etl", "warehouse", "snowflake", "databricks", "integration", "api", "webhook", "analytics", "bi"},
        [
            '"data pipeline" ("brittle" OR "manual")',
            '"Snowflake" OR "Databricks" ("cost" OR "migration")',
            '"ERP integration" OR "webhook" ("custom" OR "sync")',
            '"BI" OR "analytics" ("evaluating" OR "consolidating")',
        ],
        [
            "Maintaining brittle custom webhook glue and CSV sync scripts",
            "Slow legacy enterprise integration rollouts",
            "Fragmented operational data across ERP and CRM",
            "Evaluating API-first data orchestration platforms",
        ],
        [
            "Head of Data Engineering",
            "VP of Enterprise Architecture",
            "Director of Business Intelligence",
            "Principal Data Engineer",
            "Chief Information Officer",
        ],
        [
            "book a demo",
            "data consulting",
            "helping data teams",
            "analytics agency",
        ],
    ),
    (
        {"revops", "crm", "salesforce", "hubspot", "pipeline", "outbound", "sdr", "gtm", "sales", "attribution"},
        [
            '"RevOps" ("manual" OR "spreadsheet")',
            '"Salesforce" OR "HubSpot" ("data hygiene" OR "sync")',
            '"outbound" ("intent" OR "signals")',
            '"GTM" ("consolidating" OR "evaluating")',
        ],
        [
            "Broken handoffs between sales, ops, and finance systems",
            "Manual CRM hygiene and spreadsheet forecasting",
            "Consolidating bloated GTM point-tool stacks",
            "Evaluating automated buyer-intent or workflow tools",
        ],
        [
            "VP of Revenue Operations",
            "Director of Sales Operations",
            "Head of Growth",
            "VP of Sales",
            "GTM Systems Manager",
        ],
        [
            "book a demo",
            "lead gen agency",
            "helping B2B founders",
            "fractional RevOps",
        ],
    ),
]


def _sanitize_resolved_companies(
    resolved: list[str],
    original: list[str],
) -> list[str]:
    if not original:
        return []
    source = resolved if resolved else original
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in source:
        name = re.sub(r"\s*,\s*", " ", (raw or "").strip())
        name = re.sub(r"\s+", " ", name).strip(" ;.")
        if not name:
            continue
        key = name.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(name)
    return cleaned[:50] or list(original)


def _fallback_pain_plan(
    pitch_or_pain: str,
    target_accounts: Optional[list[str]] = None,
    territory_or_focus: Optional[str] = None,
) -> PainQueryPlan:
    """Deterministic zero-key pain query generator used in Mock Mode when GEMINI_API_KEY is unset."""
    tokens = set(re.findall(r"[a-z0-9]+", pitch_or_pain.lower()))
    best_score = 0
    best_preset: Optional[tuple[list[str], list[str], list[str], list[str]]] = None

    for keywords, queries, pains, personas, vendor_terms in DOMAIN_PRESETS:
        score = len(tokens & keywords)
        if score > best_score:
            best_score = score
            best_preset = (queries, pains, personas, vendor_terms)

    if best_preset:
        queries, pains, personas, vendor_terms = best_preset
        return PainQueryPlan(
            search_queries=list(queries),
            account_signal_keywords=["AI", "modernization", "ERP", "data platform", "integration"],
            pain_indicators=list(pains),
            ideal_personas=list(personas),
            exclude_vendor_terms=list(vendor_terms),
            excluded_persona_keywords=["sales director", "account executive", "recruiter", "employee experience"],
            resolved_companies=_sanitize_resolved_companies([], target_accounts or []),
        )

    stop = {
        "that", "this", "with", "from", "your", "have", "more", "into", "their",
        "they", "help", "helps", "automate", "automating", "platform", "solution",
        "teams", "team", "company", "companies", "software", "tool", "tools",
    }
    significant = [w for w in re.findall(r"[a-zA-Z0-9]{4,}", pitch_or_pain) if w.lower() not in stop]
    top_terms = list(dict.fromkeys(w.lower() for w in significant))[:6]
    if len(top_terms) >= 2:
        queries = [
            f'"{top_terms[0]}" ("manual" OR "spreadsheet")',
            f'"{top_terms[0]}" "{top_terms[1]}"',
            f'"{top_terms[1]}" ("evaluating" OR "automate")',
        ]
    elif top_terms:
        queries = [
            f'"{top_terms[0]}" ("manual" OR "bottleneck")',
            f'"{top_terms[0]}" ("evaluating" OR "shortlist")',
        ]
    else:
        queries = ['"manual workflow" OR "spreadsheets"', '"evaluating" "automation"']

    return PainQueryPlan(
        search_queries=queries,
        account_signal_keywords=(top_terms[:4] or ["AI", "modernization", "data", "integration"]),
        pain_indicators=[
            f"Manual bottlenecks related to {pitch_or_pain[:90].strip()}",
            "Spreadsheet workarounds and disconnected legacy systems",
            "Active vendor evaluation or shortlisting",
            "Consolidating point tools for faster ROI",
        ],
        ideal_personas=[
            "VP of Operations",
            "Director of Business Systems",
            "Head of IT & Integrations",
            "Operations Manager",
        ],
        exclude_vendor_terms=[
            "book a demo",
            "DM me for",
            "consulting agency",
            "fractional",
        ],
        excluded_persona_keywords=[
            "sales director",
            "account executive",
            "recruiter",
            "employee experience",
        ],
        resolved_companies=_sanitize_resolved_companies([], target_accounts or []),
    )


def _call_gemini_pain_plan_sync(
    api_key: str,
    pitch_or_pain: str,
    target_accounts: list[str],
    territory_or_focus: Optional[str],
    model: str = GEMINI_MODEL,
) -> PainQueryPlan:
    client = genai.Client(api_key=api_key)
    accounts_context = ", ".join(target_accounts) if target_accounts else "Market-Wide (all companies)"
    territory_context = territory_or_focus or "Any region / general B2B ICP"
    if target_accounts:
        specificity_guidance = (
            "IMPORTANT: This scan is ALREADY narrowed to a specific Book of Business via `authorsCompanies`. "
            "Use BROAD, high-recall topical queries (1-2 word industry/pain terms or simple `A OR B` pairs, "
            "e.g., `\"legacy\" OR \"modernization\"`, `\"data silos\" OR \"integration\"`, `\"SaaS\" OR \"technical debt\"`, "
            "`\"workflow\" OR \"automation\"`, `\"enterprise AI\" OR \"custom apps\"`). "
            "Overly narrow pain phrases will return 0 posts across a small list of companies; let Stage 4 scoring filter for intent."
        )
    else:
        specificity_guidance = (
            "This is a Market-Wide scan across all of LinkedIn. Use focused 2-3 word buyer-pain phrases or "
            "clean `A OR B` pairs (e.g., `\"three-way match\" OR \"invoice reconciliation\"`, "
            "`\"data silos\" OR \"integration\"`) so results stay relevant without returning 0 posts."
        )
    prompt = PAIN_QUERY_PROMPT_TEMPLATE.format(
        pitch_or_pain=pitch_or_pain,
        accounts_context=accounts_context,
        territory_context=territory_context,
        specificity_guidance=specificity_guidance,
    )
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=PainQueryPlan,
            temperature=0.2,
        ),
    )
    if response.parsed and isinstance(response.parsed, PainQueryPlan):
        result = response.parsed
    else:
        result = PainQueryPlan.model_validate_json(response.text or "{}")

    fallback = _fallback_pain_plan(pitch_or_pain, target_accounts, territory_or_focus)
    return PainQueryPlan(
        search_queries=result.search_queries[:5] or fallback.search_queries,
        account_signal_keywords=result.account_signal_keywords[:5] or fallback.account_signal_keywords,
        pain_indicators=result.pain_indicators[:5] or fallback.pain_indicators,
        ideal_personas=result.ideal_personas[:5] or fallback.ideal_personas,
        exclude_vendor_terms=result.exclude_vendor_terms[:6] or fallback.exclude_vendor_terms,
        excluded_persona_keywords=result.excluded_persona_keywords[:8] or fallback.excluded_persona_keywords,
        resolved_companies=_sanitize_resolved_companies(result.resolved_companies, target_accounts),
    )


async def generate_pain_query_plan(
    pitch_or_pain: str,
    *,
    target_accounts: Optional[list[str]] = None,
    territory_or_focus: Optional[str] = None,
    mock: bool = False,
    allow_fallback: bool = True,
    progress_cb: Optional[ProgressCallback] = None,
) -> Tuple[PainQueryPlan, int]:
    """
    Returns (PainQueryPlan, gemini_requests_made).
    In Mock Mode (`mock=True`), makes ZERO external provider calls even when
    `GEMINI_API_KEY` is configured.
    """
    accounts = target_accounts or []
    if mock:
        return _fallback_pain_plan(pitch_or_pain, accounts, territory_or_focus), 0

    settings = get_settings()
    if not settings.has_gemini_key:
        if allow_fallback:
            return _fallback_pain_plan(pitch_or_pain, accounts, territory_or_focus), 0
        raise RuntimeError("GEMINI_API_KEY is required for live pain query generation.")

    try:
        result = await call_gemini_with_retry(
            lambda model_name: _call_gemini_pain_plan_sync(
                settings.gemini_api_key,
                pitch_or_pain,
                accounts,
                territory_or_focus,
                model_name,
            ),
            primary_model=settings.gemini_model,
            label="Stage 1 query planning",
            progress_cb=progress_cb,
        )
        return result, 1
    except Exception:
        if allow_fallback:
            return _fallback_pain_plan(pitch_or_pain, accounts, territory_or_focus), 1
        raise
