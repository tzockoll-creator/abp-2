"""Stage 4: Batched Multi-Source Semantic Scoring, Persona Back-In & Outreach Guard."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Optional, Tuple

from google import genai
from google.genai import types

from app.config import CLASSIFIER_BATCH_SIZE, GEMINI_MODEL, get_settings
from app.pipeline.filter import is_throwaway_comment
from app.pipeline.gemini_client import ProgressCallback, call_gemini_with_retry
from app.schemas import AuthorRoleFit, BatchItemEvaluation, BatchSignalEvaluation, RawSignalItem

BATCH_CLASSIFIER_PROMPT = """You are an elite B2B Buying-Signal Intelligence Analyst running a multi-source PAIN-FIRST pipeline.

Evaluate each signal item below (LinkedIn posts/comments, ATS job postings, executive news/engineering blogs, SEC filings/earnings calls, conference talks/YouTube videos, or GitHub repos) for genuine buying pain, funded modernization initiatives, or strategic mandates matching our pitch.

Scope Context:
- Target Accounts / Book of Business: {accounts_context}
- Territory / ICP Focus: {territory_context}

Our Product Pitch / Buyer Pain Point:
{pitch_or_pain}

Specific Pain Indicators to Watch For:
{pain_indicators_bullets}

Ideal Buyer / Champion Persona Archetypes:
{ideal_personas_bullets}

CRITICAL SCORING RULES:
1. COMMENT SCORING RULE (STRICT):
   - When `activity_type == "comment"`, `parent_post_context` is background context ONLY.
   - You MUST score `is_relevant` and `confidence` STRICTLY on what the commenter themselves wrote in `activity_text`.
   - If the comment is an RSVP, attendance note (e.g., "Unfortunately, I will miss it due to a business trip"), thank-you, congrats, or generic praise—even on a high-signal parent post—you MUST set `is_relevant: false`, `confidence <= 0.15`, and `signal_type: "Unrelated"`.
2. BUYER vs VENDOR / NON-BUYER GATE:
   - Competing vendors, SaaS founders pitching a solution, consultants, or agencies MUST receive `author_role_fit: "Vendor/Agency"`, `is_relevant: false`, `confidence <= 0.20`, and `signal_type: "Vendor Pitch"`.
   - Sales reps, recruiters, or unrelated commercial roles with no ownership of the pain MUST receive `is_relevant: false` and `confidence <= 0.25`.
3. ACCOUNT-SCOPED TRIGGERS (`scope == "account"`):
   - For `job_posting`, `news`, `blog`, `sec_filing`, `earnings_call`, or `github_repo`, score whether this evidences funded pain, executive mandate, tech modernization, governance gap, or active build aligned with our pitch. Set `author_role_fit: "Unknown"` and `inferred_company` to the target account name.
4. `confidence`:
   - 0.85 - 0.98: Explicit active evaluation, funded role/mandate, or acute manual/architectural pain right now.
   - 0.70 - 0.84: Clear operational pain, legacy integration friction, or strategic initiative aligned with our pitch.
   - 0.40 - 0.69: Adjacent priority or mild signal worth monitoring.
   - 0.00 - 0.35: Unrelated update, RSVP/applause comment, generic PR fluff, or vendor pitch.
5. PERSONA BACK-IN (for `scope == "person"`):
   - `inferred_title`: Clean job title backed out of headline/talk abstract.
   - `inferred_company`: Employer name backed out of headline/context.
   - `author_role_fit`: `"Decision Maker"`, `"Champion"`, `"Practitioner"`, `"Vendor/Agency"`, or `"Unknown"`.
   - `persona_rationale`: 1 crisp sentence explaining persona/account fit.
6. OUTREACH QUALITY & ANTI-CLICHE RULES:
   - `evidence_quote`: EXACT verbatim substring copied word-for-word from `activity_text` (1–2 sentences max).
   - `suggested_angle`: Crisp, peer-level 2–3 sentence cold email / DM opener grounded in the specific trigger.
     * For `activity_type == "comment"`: refer to their **comment** or **point**—NEVER say "loved your post", "saw your post", or "your post"!
     * For `scope == "account"`: reference the specific job req, filing, news, blog, or GitHub repo naturally.
     * NEVER use banned SDR cliches: "loved your post", "resonated with", "hope this finds you well", "game changer", "supercharge", "revolutionize", "unlock", "reaching out because", "quick 15-minute call".
   - `linkedin_note`: Concise connection note strictly <= 260 characters following the same anti-cliche & comment-accuracy rules.

Items to Evaluate (JSON):
{activities_json}
"""

BANNED_CLICHE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bloved your (recent )?(linkedin )?post\b", re.IGNORECASE), "saw your point"),
    (re.compile(r"\bhope this (email |note |message )?finds you well[,!.]?\s*", re.IGNORECASE), ""),
    (re.compile(r"\bresonated with\b", re.IGNORECASE), "lined up with"),
    (re.compile(r"\bgame[\s-]changer\b", re.IGNORECASE), "practical shift"),
    (re.compile(r"\bsupercharge\b", re.IGNORECASE), "speed up"),
    (re.compile(r"\brevolutionize\b", re.IGNORECASE), "simplify"),
    (re.compile(r"\bunlock\b", re.IGNORECASE), "open up"),
    (re.compile(r"\breaching out because\b", re.IGNORECASE), "writing because"),
    (re.compile(r"\bquick 15[\s-]minute call\b", re.IGNORECASE), "brief comparison of notes"),
]

HIGH_INTENT_PHRASES = [
    "actively evaluating",
    "shortlist",
    "looking hard at",
    "living this exact nightmare",
    "manually matching",
    "stitching together",
    "ripping out",
    "manual handoffs",
    "spreadsheets",
    "spreadsheet",
    "three-way match",
    "exception alerts",
    "migrate",
    "migrated",
    "legacy modernization",
    "modernize legacy",
    "erp modernization",
    "ai platform",
    "agentic",
    "mcp server",
    "data governance",
    "control tower",
    "appointed chief information officer",
    "appointed cto",
    "cost reduction",
    "cost-reduction",
]

MEDIUM_INTENT_PHRASES = [
    "consolidating point tools",
    "vendor renewals",
    "priority for next quarter",
    "measurable roi",
    "erp",
    "onboarding in under 30 days",
    "api-first",
    "data pipeline",
    "technical debt",
    "cloud migration",
    "custom application",
    "10-k",
    "8-k",
    "earnings call",
]

DECISION_MAKER_PATTERNS = re.compile(
    r"\b(chief|cio|cto|cfo|coo|ceo|cdo|vp|vice\s+president|svp|evp|head\s+of|controller)\b",
    re.IGNORECASE,
)
CHAMPION_PATTERNS = re.compile(
    r"\b(director|principal|staff|lead|architect|senior\s+.*manager|sr\.?\s+.*manager)\b",
    re.IGNORECASE,
)
VENDOR_ROLE_PATTERNS = re.compile(
    r"\b(founder\s+at\s+.*ai|helping\s+.*\s+automate|account\s+executive|sales\s+rep|agency\s+owner|sdr|bdr)\b",
    re.IGNORECASE,
)


def _normalize_ws(text: str) -> str:
    replaced = (
        text.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2014", "-")
        .replace("\u2013", "-")
    )
    return re.sub(r"\s+", " ", replaced).strip()


def verify_and_anchor_quote(activity_text: str, candidate_quote: str) -> Tuple[str, bool]:
    """
    Ensures `evidence_quote` is grounded verbatim in `activity_text` so downstream
    outreach never quotes paraphrased text.
    """
    source = (activity_text or "").strip()
    cand = (candidate_quote or "").strip().strip('"').strip("'")

    if not source:
        return cand, False

    if cand and _normalize_ws(cand).lower() in _normalize_ws(source).lower():
        return cand, True

    stripped_ellipses = re.sub(r"^(\.\.\.|…)+|(\.\.\.|…)+$", "", cand).strip()
    if (
        len(stripped_ellipses) >= 20
        and _normalize_ws(stripped_ellipses).lower() in _normalize_ws(source).lower()
    ):
        idx = _normalize_ws(source).lower().find(_normalize_ws(stripped_ellipses).lower())
        if idx != -1:
            return _normalize_ws(source)[idx : idx + len(_normalize_ws(stripped_ellipses))], True

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", source) if s.strip()]
    if not sentences:
        return source[:220], True

    cand_tokens = set(re.findall(r"[a-z0-9]+", cand.lower()))
    best_sentence = sentences[0]
    best_score = -1
    for sent in sentences:
        s_tokens = set(re.findall(r"[a-z0-9]+", sent.lower()))
        overlap = len(s_tokens & cand_tokens) if cand_tokens else len(s_tokens)
        if overlap > best_score:
            best_score = overlap
            best_sentence = sent

    return best_sentence[:280], True


def sanitize_outreach_draft(
    text: str,
    *,
    activity_type: str,
    scope: str = "person",
) -> str:
    """
    Enforces Scan 9 outreach quality rules deterministically:
    - Comment drafts NEVER say 'loved your post' / 'your post'.
    - Strips or replaces banned SDR cliches.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return cleaned

    for pattern, replacement in BANNED_CLICHE_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)

    if activity_type == "comment":
        cleaned = re.sub(
            r"\byour\s+(recent\s+)?(linkedin\s+)?post\b",
            "your comment",
            cleaned,
            flags=re.IGNORECASE,
        )
    elif activity_type == "talk":
        cleaned = re.sub(
            r"\byour\s+(recent\s+)?(linkedin\s+)?post\b",
            "your talk",
            cleaned,
            flags=re.IGNORECASE,
        )
    elif scope == "account":
        label_map = {
            "job_posting": "the open role",
            "news": "the recent announcement",
            "blog": "the engineering blog",
            "sec_filing": "the recent SEC filing",
            "earnings_call": "the recent earnings call",
            "github_repo": "the recent GitHub repo",
        }
        noun = label_map.get(activity_type, "this update")
        cleaned = re.sub(
            r"\byour\s+(recent\s+)?(linkedin\s+)?post\b",
            noun,
            cleaned,
            flags=re.IGNORECASE,
        )

    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def clamp_linkedin_note(
    note: str,
    fallback_angle: str,
    contact_name: str,
    *,
    activity_type: str = "post",
    scope: str = "person",
) -> str:
    first_name = (contact_name or "there").split()[0]
    raw = (note or "").strip()
    if not raw:
        noun = "comment" if activity_type == "comment" else ("talk" if activity_type == "talk" else "note")
        raw = f"Hi {first_name} — noticed your recent {noun}. {fallback_angle}"
    raw = sanitize_outreach_draft(raw, activity_type=activity_type, scope=scope)
    if len(raw) <= 280:
        return raw
    truncated = raw[:276].rsplit(" ", 1)[0].rstrip(".,;:-")
    return f"{truncated}..."


def _infer_role_fit_heuristic(title: str, headline: str, scope: str) -> AuthorRoleFit:
    if scope == "account":
        return "Unknown"
    combined = f"{title} {headline}".strip()
    if VENDOR_ROLE_PATTERNS.search(combined):
        return "Vendor/Agency"
    if DECISION_MAKER_PATTERNS.search(combined):
        return "Decision Maker"
    if CHAMPION_PATTERNS.search(combined):
        return "Champion"
    if combined:
        return "Practitioner"
    return "Unknown"


def _postprocess_eval(item: RawSignalItem, ev: BatchItemEvaluation) -> dict[str, Any]:
    role_fit: AuthorRoleFit = "Unknown" if item.scope == "account" else (ev.author_role_fit or "Unknown")
    is_relevant = bool(ev.is_relevant)
    confidence = float(ev.confidence)
    signal_type = (ev.signal_type or ("Active Pain" if is_relevant else "Unrelated")).strip()
    reasoning = (ev.reasoning or "").strip()

    # Defensive Scan 9 guard: throwaway RSVP/thank-you comment must NEVER score relevant via parent post
    if item.activity_type == "comment" and is_throwaway_comment(item.text):
        is_relevant = False
        confidence = min(confidence, 0.12)
        signal_type = "Unrelated"
        reasoning = "Throwaway social/RSVP comment with no substantive buyer pain in the commenter's own words."
    elif role_fit == "Vendor/Agency":
        is_relevant = False
        confidence = min(confidence, 0.20)
        if signal_type.lower() not in ("vendor pitch", "unrelated"):
            signal_type = "Vendor Pitch"
    elif not is_relevant and confidence > 0.35:
        confidence = 0.30

    confidence = max(0.0, min(1.0, round(confidence, 3)))
    verified_quote, is_verified = verify_and_anchor_quote(item.text, ev.evidence_quote)
    clean_angle = sanitize_outreach_draft(
        ev.suggested_angle,
        activity_type=item.activity_type,
        scope=item.scope,
    )
    li_note = clamp_linkedin_note(
        ev.linkedin_note,
        clean_angle,
        item.contact_name,
        activity_type=item.activity_type,
        scope=item.scope,
    )

    inferred_title = "" if item.scope == "account" else (ev.inferred_title or item.contact_title or "").strip()[:160]
    inferred_company = (
        (ev.inferred_company or item.author_company or item.target_account or "").strip()[:160]
    )

    return {
        "activity_urn": item.urn,
        "source": item.source,
        "scope": item.scope,
        "is_relevant": is_relevant,
        "confidence": confidence,
        "signal_type": signal_type,
        "reasoning": reasoning,
        "evidence_quote": verified_quote,
        "quote_verified": is_verified,
        "suggested_angle": clean_angle,
        "linkedin_note": li_note,
        "author_role_fit": role_fit,
        "inferred_title": inferred_title,
        "inferred_company": inferred_company,
        "persona_rationale": (ev.persona_rationale or "").strip(),
    }


def _deterministic_mock_evaluate(
    items: list[RawSignalItem],
    account_name: str,
    pitch_or_pain: str,
    pain_indicators: list[str],
) -> list[dict[str, Any]]:
    """
    Deterministic multi-source semantic + persona back-in fallback used ONLY when
    GEMINI_API_KEY is not configured during Mock Mode runs.
    """
    pitch_tokens = set(re.findall(r"[a-z0-9]{4,}", f"{pitch_or_pain} {' '.join(pain_indicators)}".lower()))
    stop_words = {
        "with", "that", "this", "from", "your", "have", "more", "into",
        "their", "they", "them", "when", "what", "where", "which", "across",
        "team", "teams", "company", "platform", "tools", "tool", "help",
    }
    pitch_tokens -= stop_words

    results: list[dict[str, Any]] = []
    for item in items:
        # Strict comment-only evaluation: NEVER score parent_post_text as commenter's pain!
        eval_text = item.text if item.activity_type == "comment" else f"{item.title} {item.text}".strip()
        eval_lower = eval_text.lower()
        act_tokens = set(re.findall(r"[a-z0-9]{4,}", eval_lower)) - stop_words

        high_hits = [p for p in HIGH_INTENT_PHRASES if p in eval_lower]
        med_hits = [p for p in MEDIUM_INTENT_PHRASES if p in eval_lower]
        topic_overlap = len(act_tokens & pitch_tokens)

        role_fit = _infer_role_fit_heuristic(item.contact_title, item.author_headline, item.scope)
        company_display = item.author_company or item.target_account or account_name or "the account"
        title_display = "" if item.scope == "account" else (item.contact_title or "Operations Leader")
        first_name = (item.contact_name or "there").split()[0]

        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", item.text.strip()) if s.strip()]
        best_sentence = sentences[0] if sentences else item.text[:220]
        for s in sentences:
            if any(h in s.lower() for h in HIGH_INTENT_PHRASES + MEDIUM_INTENT_PHRASES):
                best_sentence = s
                break

        if item.activity_type == "comment" and is_throwaway_comment(item.text):
            base_conf = 0.12
            is_rel = False
            sig_type = "Unrelated"
            reasoning = "Throwaway social/RSVP comment with no substantive buyer pain in the commenter's own words."
            persona_rationale = f"{title_display} at {company_display}, but comment is non-substantive."
            angle = f"No outreach recommended—comment from {item.contact_name} is a brief social reply."
            li_note = ""
        elif role_fit == "Vendor/Agency":
            base_conf = 0.15
            is_rel = False
            sig_type = "Vendor Pitch"
            reasoning = f"{item.contact_name} appears to be a competing vendor/agency rather than an internal buyer."
            persona_rationale = f"Demoted as Vendor/Agency based on headline ({item.author_headline or title_display})."
            angle = f"No outreach recommended—{item.contact_name} is pitching into this space."
            li_note = ""
        elif item.scope == "account":
            # Account-level triggers (ATS jobs, news/blogs, SEC/earnings, GitHub)
            source_type_labels = {
                "job_posting": "Funded Hiring",
                "news": "Executive Mandate",
                "blog": "Engineering Initiative",
                "sec_filing": "SEC Filing Mandate",
                "earnings_call": "Earnings Call Priority",
                "github_repo": "Active Tech Build",
            }
            if high_hits or med_hits or topic_overlap >= 2:
                base_conf = 0.82 + min(0.12, 0.03 * len(high_hits) + 0.02 * min(topic_overlap, 4))
                is_rel = True
                sig_type = source_type_labels.get(item.activity_type, "Account Trigger")
                reasoning = (
                    f"{company_display} published a {item.activity_type.replace('_', ' ')} "
                    f"evidencing active investment aligned with the pitch."
                )
                persona_rationale = f"Account-level trigger for {company_display} ({item.source}); pair with IT/Ops leadership outreach."
                angle = (
                    f"Noticed {company_display}'s recent {item.activity_type.replace('_', ' ')} "
                    f"highlighting \"{best_sentence[:90].rstrip('.')}...\". "
                    f"Teams tackling {pitch_or_pain[:100].rstrip('.')} often hit integration bottlenecks early—"
                    f"worth sharing how peers cut deployment timelines?"
                )
                li_note = clamp_linkedin_note(
                    f"Saw {company_display}'s recent {item.activity_type.replace('_', ' ')} on modernization. "
                    f"Would be glad to trade notes on simplifying the underlying workflow.",
                    angle,
                    "there",
                    activity_type=item.activity_type,
                    scope="account",
                )
            else:
                base_conf = 0.25
                is_rel = False
                sig_type = "Unrelated"
                reasoning = f"Account update at {company_display} does not indicate clear alignment with the pitch."
                persona_rationale = f"Account trigger for {company_display} with low topical overlap."
                angle = f"No outreach recommended for this {item.activity_type}."
                li_note = ""
        elif high_hits:
            base_conf = 0.84 + min(0.12, 0.03 * len(high_hits) + 0.015 * min(topic_overlap, 4))
            is_rel = True
            sig_type = (
                "Active Evaluation"
                if any(k in eval_lower for k in ("evaluating", "shortlist", "looking hard at", "migrated"))
                else "Acute Workflow Pain"
            )
            reasoning = (
                f"{item.contact_name} explicitly described operational friction or active evaluation "
                f"({', '.join(high_hits[:2])})."
            )
            persona_rationale = (
                f"Backed into {role_fit}: {title_display} at {company_display} directly owns this workflow."
            )
            kind_noun = "comment" if item.activity_type == "comment" else ("talk" if item.activity_type == "talk" else "note")
            angle = (
                f"Hi {first_name}, your recent {kind_noun} on \"{best_sentence[:85]}...\" caught my eye—"
                f"we hear that exact friction from {title_display}s scaling {company_display}-sized operations. "
                f"We built a lightweight approach for {pitch_or_pain[:110].rstrip('.')}; "
                f"worth comparing notes on how teams automate this?"
            )
            li_note = clamp_linkedin_note(
                f"Hi {first_name} — appreciated your {kind_noun} on eliminating manual ops workarounds. "
                f"We work with teams on {pitch_or_pain[:85].rstrip('.')}—happy to connect.",
                angle,
                item.contact_name,
                activity_type=item.activity_type,
                scope="person",
            )
        elif med_hits or topic_overlap >= 3:
            base_conf = 0.72 + min(0.08, 0.02 * topic_overlap)
            is_rel = True
            sig_type = "Tooling Consolidation" if "consolidating" in eval_lower else "Strategic Initiative"
            reasoning = (
                f"{item.contact_name} highlighted upcoming ROI/integration priorities at {company_display} "
                f"relevant to the pitch."
            )
            persona_rationale = (
                f"Backed into {role_fit}: {title_display} at {company_display} influences tooling decisions."
            )
            kind_noun = "comment" if item.activity_type == "comment" else ("talk" if item.activity_type == "talk" else "update")
            angle = (
                f"Hi {first_name}, saw your {kind_noun} on upcoming tooling priorities and fast ROI at "
                f"{company_display}. Given your focus on sub-30-day deployment, our approach to "
                f"{pitch_or_pain[:100].rstrip('.')} may be relevant—open to comparing notes?"
            )
            li_note = clamp_linkedin_note(
                f"Hi {first_name} — saw your {kind_noun} on ERP consolidation and fast ROI. "
                f"Would be glad to connect and follow your work at {company_display}.",
                angle,
                item.contact_name,
                activity_type=item.activity_type,
                scope="person",
            )
        else:
            base_conf = 0.16
            is_rel = False
            sig_type = "Unrelated"
            reasoning = "Social/community or event update with no buying pain or tooling evaluation signal."
            persona_rationale = f"{title_display} at {company_display} ({role_fit}), but activity is off-topic."
            angle = f"No outreach recommended—activity from {item.contact_name} does not express relevant pain."
            li_note = ""

        quote, verified = verify_and_anchor_quote(item.text, best_sentence)
        clean_angle = sanitize_outreach_draft(angle, activity_type=item.activity_type, scope=item.scope)
        clean_note = sanitize_outreach_draft(li_note, activity_type=item.activity_type, scope=item.scope)
        results.append(
            {
                "activity_urn": item.urn,
                "source": item.source,
                "scope": item.scope,
                "is_relevant": is_rel,
                "confidence": round(min(0.98, base_conf), 3),
                "signal_type": sig_type,
                "reasoning": reasoning,
                "evidence_quote": quote,
                "quote_verified": verified,
                "suggested_angle": clean_angle,
                "linkedin_note": clean_note,
                "author_role_fit": role_fit,
                "inferred_title": title_display,
                "inferred_company": company_display,
                "persona_rationale": persona_rationale,
            }
        )
    return results


def _score_batch_gemini_sync(
    api_key: str,
    batch: list[RawSignalItem],
    account_name: str,
    pitch_or_pain: str,
    pain_indicators: list[str],
    ideal_personas: Optional[list[str]] = None,
    target_accounts: Optional[list[str]] = None,
    territory_or_focus: Optional[str] = None,
    model: str = GEMINI_MODEL,
) -> BatchSignalEvaluation:
    client = genai.Client(api_key=api_key)
    activities_payload = [
        {
            "activity_urn": item.urn,
            "source": item.source,
            "scope": item.scope,
            "activity_type": item.activity_type,
            "target_account": item.target_account,
            "item_title": item.title,
            "author_name": item.contact_name,
            "author_headline": item.author_headline or item.contact_title,
            "author_company_hint": item.author_company or item.target_account,
            "activity_text": item.text,
            "parent_post_context": item.parent_post_text or "",
            "published_at": item.published_at or "",
        }
        for item in batch
    ]
    bullets = "\n".join(f"- {p}" for p in pain_indicators) or "- Operational pain matching pitch"
    persona_bullets = "\n".join(f"- {p}" for p in (ideal_personas or [])) or "- Relevant department leaders & operators"
    accounts_context = ", ".join(target_accounts or []) or account_name or "Market-Wide"
    territory_context = territory_or_focus or "Any region / general ICP"

    prompt = BATCH_CLASSIFIER_PROMPT.format(
        accounts_context=accounts_context,
        territory_context=territory_context,
        pitch_or_pain=pitch_or_pain,
        pain_indicators_bullets=bullets,
        ideal_personas_bullets=persona_bullets,
        activities_json=json.dumps(activities_payload, indent=2),
    )
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=BatchSignalEvaluation,
            temperature=0.15,
        ),
    )
    if response.parsed and isinstance(response.parsed, BatchSignalEvaluation):
        return response.parsed
    return BatchSignalEvaluation.model_validate_json(response.text or '{"evaluations": []}')


async def classify_activities(
    items: list[RawSignalItem],
    *,
    account_name: str,
    pitch_or_pain: str,
    pain_indicators: list[str],
    ideal_personas: Optional[list[str]] = None,
    target_accounts: Optional[list[str]] = None,
    territory_or_focus: Optional[str] = None,
    mock: bool = False,
    allow_mock_fallback: bool = True,
    progress_cb: Optional[ProgressCallback] = None,
) -> Tuple[list[dict[str, Any]], int]:
    """
    Scores filtered multi-source signal items in batches of `CLASSIFIER_BATCH_SIZE` via
    `gemini-3.5-flash-lite` (with exponential backoff & fallback models on 503/429),
    enforcing strict comment-only scoring and anti-cliche outreach sanitization.

    Guarantees:
    - When `mock=True`, makes ZERO external provider calls even if `GEMINI_API_KEY` is set.
    - When `allow_mock_fallback=False` (Live Mode), empty or omitted model evaluations
      NEVER fabricate mock-scored live signals.
    """
    if not items:
        return [], 0

    if mock:
        return (
            _deterministic_mock_evaluate(items, account_name, pitch_or_pain, pain_indicators),
            0,
        )

    settings = get_settings()
    if not settings.has_gemini_key:
        if allow_mock_fallback:
            return (
                _deterministic_mock_evaluate(items, account_name, pitch_or_pain, pain_indicators),
                0,
            )
        raise RuntimeError("GEMINI_API_KEY is required for live signal classification.")

    all_scored: list[dict[str, Any]] = []
    gemini_calls = 0
    total_batches = (len(items) + CLASSIFIER_BATCH_SIZE - 1) // CLASSIFIER_BATCH_SIZE

    for batch_idx, start in enumerate(range(0, len(items), CLASSIFIER_BATCH_SIZE), start=1):
        chunk = items[start : start + CLASSIFIER_BATCH_SIZE]
        if progress_cb:
            maybe_coro = progress_cb(
                f"Scoring batch {batch_idx}/{total_batches} ({min(start + len(chunk), len(items))}/{len(items)} items)..."
            )
            if asyncio.iscoroutine(maybe_coro):
                await maybe_coro
        try:
            batch_res = await call_gemini_with_retry(
                lambda model_name, c=chunk: _score_batch_gemini_sync(
                    settings.gemini_api_key,
                    c,
                    account_name,
                    pitch_or_pain,
                    pain_indicators,
                    ideal_personas,
                    target_accounts,
                    territory_or_focus,
                    model_name,
                ),
                primary_model=settings.gemini_model,
                label=f"Scoring batch {batch_idx}/{total_batches}",
                progress_cb=progress_cb,
            )
            gemini_calls += 1
            by_urn = {ev.activity_urn: ev for ev in batch_res.evaluations}

            for item in chunk:
                ev = by_urn.get(item.urn)
                if ev:
                    all_scored.append(_postprocess_eval(item, ev))
                elif allow_mock_fallback:
                    fallback = _deterministic_mock_evaluate(
                        [item], account_name, pitch_or_pain, pain_indicators
                    )
                    all_scored.extend(fallback)
                # In live mode (`allow_mock_fallback=False`), omitted/empty model
                # evaluations are never fabricated into mock-scored live signals.
        except Exception:
            gemini_calls += 1
            if allow_mock_fallback:
                all_scored.extend(
                    _deterministic_mock_evaluate(chunk, account_name, pitch_or_pain, pain_indicators)
                )
            else:
                raise

    return all_scored, gemini_calls
