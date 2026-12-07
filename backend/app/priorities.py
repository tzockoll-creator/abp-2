"""Phase 3: Explainable 5-Dimension Account Priority Engine & Sourced Account Brief Builder.

Design principles:
- Replaces highest-single-signal ranking with five separate, transparent dimensions:
  Fit, Timing, Evidence, Access, and Disqualifiers (configurable weights).
- Deduplicates syndicated announcements BEFORE counting corroboration so repeated copies
  of one announcement never inflate priority.
- Distinguishes explicit evaluation / acute pain from contextual hiring or technical activity,
  and applies transparent recency decay to timing signals.
- Treats incomplete research as explicit uncertainty, NEVER as proof of poor fit.
- Never presents priority scores as purchase probabilities.
- Returns fewer recommendations when supporting evidence is insufficient.
- Produces sourced Account Briefs where every factual claim cites evidence IDs/dates/URLs,
  every hypothesis is visibly labeled `HYPOTHESIS`, and unknown budget remains `unknown`.
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from app import accounts as accounts_store
from app import buying_committee as bc_service
from app.config import ALL_SOURCES
from app.db import get_db, utc_now_iso
from app.sources.utils import parse_iso_datetime

DEFAULT_WEIGHTS: dict[str, float] = {
    "fit": 0.30,
    "timing": 0.25,
    "evidence": 0.30,
    "access": 0.15,
    "disqualifiers": 0.35,
}

EXPLICIT_EVALUATION_SIGNAL_TYPES = {
    "active evaluation",
    "acute workflow pain",
    "executive mandate",
    "active buying pain",
}

EXPLICIT_EVALUATION_PHRASES = (
    "actively evaluating",
    "shortlist",
    "shortlisting",
    "rfp",
    "rfi",
    "vendor evaluation",
    "evaluating vendors",
    "replacing our",
    "ripping out",
    "looking hard at",
    "need a solution",
    "living this exact nightmare",
)

CONTEXTUAL_SOURCES = {"jobs", "news_blogs", "sec_edgar", "github"}

BUDGET_EVIDENCE_RE = re.compile(
    r"(\$\s?\d+(?:\.\d+)?\s?(?:k|m|b|million|billion|thousand)?\b|"
    r"\b(?:approved|allocated|earmarked|secured)\s+(?:a\s+)?(?:budget|funding|capex|investment)\b|"
    r"\bbudget\s+of\s+\$?\d+)",
    re.IGNORECASE,
)

DECISION_MAKER_RE = re.compile(
    r"\b(chief|cio|cto|cfo|coo|ceo|cdo|vp|vice\s+president|svp|evp|head\s+of|controller)\b",
    re.IGNORECASE,
)
CHAMPION_RE = re.compile(
    r"\b(director|principal|staff|lead|architect|senior\s+.*manager|sr\.?\s+.*manager)\b",
    re.IGNORECASE,
)

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "have",
    "has", "had", "will", "would", "could", "should", "into", "about", "their", "our",
    "your", "they", "them", "been", "being", "over", "under", "more", "most", "very",
    "new", "announces", "announced", "press", "release", "news", "wire", "business",
    "company", "corp", "inc", "llc", "today", "says", "said",
}

GENERIC_POST_PHRASES = (
    "excited to share",
    "great event",
    "interesting trend",
    "thinking about",
    "ai is changing everything",
    "digital transformation is important",
    "proud to announce",
)


def _safe_json(raw: Any, fallback: Any) -> Any:
    if not raw:
        return fallback
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _tokenize_significant(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9]{3,}", (text or "").lower())
    return {t for t in tokens if t not in STOPWORDS}


def _normalize_text_for_dedup(text: str) -> str:
    cleaned = re.sub(r"https?://\S+", " ", (text or "").lower())
    cleaned = re.sub(r"\([^)]{1,40}\)", " ", cleaned)  # strip publisher parentheticals like (PR Newswire)
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def timing_decay_factor(
    published_at: Optional[str],
    *,
    now: Optional[datetime] = None,
) -> tuple[float, Optional[int]]:
    """
    Transparent recency decay curve for timing signals.
    Returns (decay_multiplier, age_days_or_None).
    """
    dt = parse_iso_datetime(published_at)
    if not dt:
        return 0.55, None
    ref = now or datetime.now(timezone.utc)
    age_days = max(0, int((ref - dt).total_seconds() // 86400))
    if age_days <= 14:
        return 1.00, age_days
    if age_days <= 45:
        return 0.85, age_days
    if age_days <= 90:
        return 0.65, age_days
    if age_days <= 180:
        return 0.35, age_days
    return 0.15, age_days


def classify_signal_class(item: dict[str, Any]) -> str:
    """
    Distinguishes:
    - `explicit_evaluation`: direct active evaluation, acute workflow pain, or executive mandate
    - `contextual_activity`: funded hiring, engineering blog, SEC filing, news, GitHub, or talk
    - `negative_or_noise`: irrelevant, dismissed, or vendor/agency pitch
    """
    status = str(item.get("status") or "new").lower()
    is_relevant = bool(item.get("is_relevant", True))
    sig_type = str(item.get("signal_type") or "").strip().lower()
    if status == "dismissed" or not is_relevant or sig_type in ("vendor pitch", "unrelated"):
        return "negative_or_noise"

    text_low = f"{item.get('raw_text') or ''} {item.get('evidence_quote') or ''}".lower()
    source = str(item.get("source") or "linkedin").lower()

    if sig_type in EXPLICIT_EVALUATION_SIGNAL_TYPES:
        # Even if labeled generically, confirm contextual sources only count as explicit
        # when explicit evaluation/mandate language appears
        if source in CONTEXTUAL_SOURCES and sig_type != "executive mandate":
            if any(p in text_low for p in EXPLICIT_EVALUATION_PHRASES):
                return "explicit_evaluation"
            return "contextual_activity"
        return "explicit_evaluation"

    if any(p in text_low for p in EXPLICIT_EVALUATION_PHRASES):
        return "explicit_evaluation"

    return "contextual_activity"


def is_syndicated_duplicate(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """
    Detects syndicated reprints / wire copies of the same announcement across different
    publishers or URLs so repeated copies never inflate corroboration.
    """
    if a.get("content_hash") and a.get("content_hash") == b.get("content_hash"):
        return True
    url_a = str(a.get("source_url") or "").strip().lower().rstrip("/")
    url_b = str(b.get("source_url") or "").strip().lower().rstrip("/")
    if url_a and url_b and url_a == url_b:
        return True

    title_a = _normalize_text_for_dedup(str(a.get("title") or ""))
    title_b = _normalize_text_for_dedup(str(b.get("title") or ""))
    if len(title_a) >= 20 and len(title_b) >= 20:
        t_ratio = difflib.SequenceMatcher(None, title_a, title_b).ratio()
        t_jacc = _jaccard(_tokenize_significant(title_a), _tokenize_significant(title_b))
        if t_ratio >= 0.80 or (t_jacc >= 0.72 and len(_tokenize_significant(title_a)) >= 4):
            return True

    body_a = _normalize_text_for_dedup(str(a.get("raw_text") or a.get("evidence_quote") or ""))
    body_b = _normalize_text_for_dedup(str(b.get("raw_text") or b.get("evidence_quote") or ""))
    if len(body_a) >= 40 and len(body_b) >= 40:
        b_tokens_a = _tokenize_significant(body_a)
        b_tokens_b = _tokenize_significant(body_b)
        b_jacc = _jaccard(b_tokens_a, b_tokens_b)
        if b_jacc >= 0.70 and min(len(b_tokens_a), len(b_tokens_b)) >= 6:
            return True
        b_ratio = difflib.SequenceMatcher(None, body_a[:400], body_b[:400]).ratio()
        if b_ratio >= 0.78:
            return True

    return False


@dataclass
class EvidenceCluster:
    representative: dict[str, Any]
    evidence_ids: list[int]
    syndicated_copies_collapsed: int
    sources_in_cluster: list[str]


def deduplicate_syndicated_evidence(items: list[dict[str, Any]]) -> tuple[list[EvidenceCluster], int]:
    """
    Collapses syndicated copies of the same announcement into single corroboration clusters.
    Returns (clusters, total_syndicated_duplicates_collapsed).
    """
    # Order highest confidence / earliest primary record first
    ordered = sorted(
        items,
        key=lambda x: (
            float(x.get("confidence") or 0.0),
            len(str(x.get("raw_text") or "")),
            -(int(x.get("evidence_id") or 0)),
        ),
        reverse=True,
    )
    clusters: list[EvidenceCluster] = []
    collapsed_total = 0

    for item in ordered:
        matched_cluster: Optional[EvidenceCluster] = None
        for cluster in clusters:
            if is_syndicated_duplicate(cluster.representative, item):
                matched_cluster = cluster
                break
        ev_id = int(item["evidence_id"])
        src = str(item.get("source") or "linkedin")
        if matched_cluster is not None:
            matched_cluster.evidence_ids.append(ev_id)
            matched_cluster.syndicated_copies_collapsed += 1
            if src not in matched_cluster.sources_in_cluster:
                matched_cluster.sources_in_cluster.append(src)
            collapsed_total += 1
        else:
            clusters.append(
                EvidenceCluster(
                    representative=item,
                    evidence_ids=[ev_id],
                    syndicated_copies_collapsed=0,
                    sources_in_cluster=[src],
                )
            )
    return clusters, collapsed_total


def _normalize_weights(custom: Optional[dict[str, float]]) -> dict[str, float]:
    merged = dict(DEFAULT_WEIGHTS)
    if custom:
        for k in DEFAULT_WEIGHTS:
            if k in custom and custom[k] is not None:
                merged[k] = max(0.0, min(1.0, float(custom[k])))
    pos_sum = merged["fit"] + merged["timing"] + merged["evidence"] + merged["access"]
    if pos_sum <= 0:
        return dict(DEFAULT_WEIGHTS)
    return merged


def _load_account_scoring_context(account_id: int) -> Optional[dict[str, Any]]:
    acct = accounts_store.get_account(account_id)
    if not acct:
        return None

    with get_db() as conn:
        # Join evidence with latest assessment (if any) so every evidence item is traceable
        rows = conn.execute(
            """
            SELECT
                e.id AS evidence_id,
                e.external_urn,
                e.source,
                e.scope,
                e.activity_type,
                e.source_url,
                e.title,
                e.raw_text,
                e.published_at,
                e.retrieved_at,
                e.content_hash,
                e.attribution_status,
                a.id AS assessment_id,
                a.product_profile_id,
                a.is_relevant,
                a.confidence,
                a.signal_type,
                a.reasoning,
                a.uncertainty,
                a.evidence_quote,
                a.quote_verified,
                a.suggested_angle,
                a.status,
                a.dismiss_reason,
                a.assessed_at
            FROM evidence e
            LEFT JOIN assessments a
                ON a.id = (
                    SELECT a2.id FROM assessments a2
                    WHERE a2.account_id = e.account_id
                      AND (
                          a2.evidence_ids_json LIKE '%[' || e.id || ']%'
                          OR a2.evidence_ids_json LIKE '%[' || e.id || ',%'
                          OR a2.evidence_ids_json LIKE '%,' || e.id || ']%'
                          OR a2.evidence_ids_json LIKE '%, ' || e.id || ']%'
                          OR a2.evidence_ids_json LIKE '%, ' || e.id || ',%'
                      )
                    ORDER BY a2.assessed_at DESC, a2.id DESC
                    LIMIT 1
                )
            WHERE e.account_id = ?
            ORDER BY COALESCE(e.published_at, e.retrieved_at) DESC, e.id DESC
            """,
            (account_id,),
        ).fetchall()

    evidence_items: list[dict[str, Any]] = []
    for r in rows:
        evidence_items.append(
            {
                "evidence_id": int(r["evidence_id"]),
                "external_urn": str(r["external_urn"]),
                "source": str(r["source"] or "linkedin"),
                "scope": str(r["scope"] or "person"),
                "activity_type": str(r["activity_type"] or "post"),
                "source_url": str(r["source_url"] or ""),
                "title": r["title"],
                "raw_text": str(r["raw_text"] or ""),
                "published_at": r["published_at"],
                "retrieved_at": str(r["retrieved_at"] or ""),
                "content_hash": str(r["content_hash"] or ""),
                "attribution_status": str(r["attribution_status"] or "inferred"),
                "assessment_id": r["assessment_id"],
                "product_profile_id": r["product_profile_id"],
                "is_relevant": bool(r["is_relevant"]) if r["is_relevant"] is not None else True,
                "confidence": float(r["confidence"]) if r["confidence"] is not None else 0.5,
                "signal_type": str(r["signal_type"] or "Contextual Signal"),
                "reasoning": str(r["reasoning"] or ""),
                "uncertainty": r["uncertainty"],
                "evidence_quote": str(r["evidence_quote"] or str(r["raw_text"] or "")[:200]),
                "quote_verified": bool(r["quote_verified"]) if r["quote_verified"] is not None else True,
                "suggested_angle": str(r["suggested_angle"] or ""),
                "status": str(r["status"] or "new"),
                "dismiss_reason": r["dismiss_reason"],
                "assessed_at": r["assessed_at"],
            }
        )

    committee = bc_service.get_buying_committee(account_id)
    stakeholders = committee["stakeholders"] if committee else []
    return {
        "account": acct,
        "evidence_items": evidence_items,
        "stakeholders": stakeholders,
        "buying_committee": committee,
    }


def _get_previous_snapshot(
    account_id: int, product_profile_id: Optional[int]
) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        if product_profile_id is None:
            row = conn.execute(
                """
                SELECT * FROM account_priority_snapshots
                WHERE account_id = ? AND product_profile_id IS NULL
                ORDER BY id DESC LIMIT 1
                """,
                (account_id,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM account_priority_snapshots
                WHERE account_id = ? AND product_profile_id = ?
                ORDER BY id DESC LIMIT 1
                """,
                (account_id, product_profile_id),
            ).fetchone()
    if not row:
        return None
    return {
        "id": int(row["id"]),
        "priority_score": float(row["priority_score"]),
        "fit_score": float(row["fit_score"]),
        "timing_score": float(row["timing_score"]),
        "evidence_score": float(row["evidence_score"]),
        "access_score": float(row["access_score"]),
        "disqualifier_penalty": float(row["disqualifier_penalty"]),
        "independent_evidence_count": int(row["independent_evidence_count"]),
        "reasons": _safe_json(row["reasons_json"], []),
        "snapshot_at": str(row["snapshot_at"]),
    }


def _save_snapshot(
    account_id: int,
    product_profile_id: Optional[int],
    result: dict[str, Any],
) -> None:
    dims = result["dimensions"]
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO account_priority_snapshots (
                account_id, product_profile_id, priority_score,
                fit_score, timing_score, evidence_score, access_score,
                disqualifier_penalty, recommended, independent_evidence_count,
                reasons_json, snapshot_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                product_profile_id,
                float(result["priority_score"]),
                float(dims["fit"]["score"]),
                float(dims["timing"]["score"]),
                float(dims["evidence"]["score"]),
                float(dims["access"]["score"]),
                float(dims["disqualifiers"]["score"]),
                1 if result["recommended"] else 0,
                int(result["independent_evidence_count"]),
                json.dumps(result["top_reasons"]),
                utc_now_iso(),
            ),
        )


def score_account_priority(
    account_id: int,
    *,
    profile: Optional[dict[str, Any]] = None,
    weights: Optional[dict[str, float]] = None,
    min_priority_score: float = 35.0,
    now: Optional[datetime] = None,
    save_snapshot: bool = False,
) -> Optional[dict[str, Any]]:
    """
    Computes the transparent 5-dimension priority evaluation for a single durable account.
    """
    ctx = _load_account_scoring_context(account_id)
    if not ctx:
        return None

    acct = ctx["account"]
    evidence_items = ctx["evidence_items"]
    stakeholders = ctx["stakeholders"]
    eff_weights = _normalize_weights(weights)
    ref_now = now or datetime.now(timezone.utc)
    profile_id = int(profile["id"]) if profile else None

    # Partition evidence into active relevant vs negative/dismissed
    positive_items: list[dict[str, Any]] = []
    negative_items: list[dict[str, Any]] = []
    for item in evidence_items:
        sig_class = classify_signal_class(item)
        item["signal_class"] = sig_class
        if sig_class == "negative_or_noise":
            negative_items.append(item)
        else:
            positive_items.append(item)

    # Deduplicate syndicated copies BEFORE counting corroboration!
    clusters, syndicated_collapsed = deduplicate_syndicated_evidence(positive_items)
    independent_count = len(clusters)
    distinct_sources = sorted({c.representative["source"] for c in clusters})

    # Research coverage / uncertainty assessment (incomplete research != poor fit!)
    coverage = acct.get("coverage") or {}
    researched_sources = [
        src for src in ALL_SOURCES if (coverage.get(src) or {}).get("status") in ("succeeded", "empty")
    ]
    failed_sources = [
        src for src in ALL_SOURCES if (coverage.get(src) or {}).get("status") == "failed"
    ]
    pending_sources = [
        src
        for src in ALL_SOURCES
        if (coverage.get(src) or {}).get("status", "pending") in ("pending", "skipped", "unavailable")
    ]
    coverage_ratio = len(researched_sources) / max(1, len(ALL_SOURCES))
    if coverage_ratio >= 0.67 and not failed_sources:
        uncertainty_level = "low"
    elif coverage_ratio >= 0.33:
        uncertainty_level = "medium"
    else:
        uncertainty_level = "high"

    # ------------------------------------------------------------------
    # 1. FIT (0-100): Product/ICP relevance (never penalized for incomplete research)
    # ------------------------------------------------------------------
    fit_reasons: list[str] = []
    fit_score = 0.0

    # Account metadata / profile alignment
    acct_text_blob = " ".join(
        filter(
            None,
            [
                acct.get("industry"),
                acct.get("business_context"),
                acct.get("notes"),
                acct.get("opportunity_context"),
                " ".join(str(t.get("name") or "") for t in acct.get("known_technologies") or []),
            ],
        )
    ).lower()
    evidence_text_blob = " ".join(
        f"{c.representative.get('title') or ''} {c.representative.get('raw_text') or ''}"
        for c in clusters
    ).lower()
    combined_blob = f"{acct_text_blob} {evidence_text_blob}"

    profile_terms: list[str] = []
    if profile:
        for phrase in [
            profile.get("pitch_or_pain") or "",
            *(profile.get("target_problems") or []),
        ]:
            profile_terms.extend(sorted(_tokenize_significant(str(phrase))))
        profile_terms = list(dict.fromkeys(profile_terms))

    if clusters:
        avg_conf = sum(float(c.representative.get("confidence") or 0.0) for c in clusters) / len(clusters)
        max_conf = max(float(c.representative.get("confidence") or 0.0) for c in clusters)
        # Base fit from assessed relevance
        fit_score = min(75.0, (0.55 * avg_conf + 0.45 * max_conf) * 80.0)
        fit_reasons.append(
            f"Matched {independent_count} deduplicated signal cluster(s) (avg relevance {avg_conf:.2f})"
        )
    elif acct_text_blob.strip():
        fit_score = 35.0
        fit_reasons.append("Account profile metadata available; awaiting research evidence")
    else:
        fit_score = 0.0
        fit_reasons.append("No fit evidence yet (incomplete research — treated as uncertainty, not poor fit)")

    if profile_terms and combined_blob.strip():
        matched_terms = [t for t in profile_terms if re.search(rf"\b{re.escape(t)}\b", combined_blob)]
        overlap_ratio = len(matched_terms) / max(1, min(len(profile_terms), 10))
        term_bonus = min(25.0, overlap_ratio * 25.0)
        if term_bonus >= 5.0:
            fit_score = min(100.0, fit_score + term_bonus)
            fit_reasons.append(
                f"Aligns with product profile '{profile['name']}' terms ({', '.join(matched_terms[:4])})"
            )
    elif acct.get("known_technologies"):
        fit_score = min(100.0, fit_score + 10.0)
        fit_reasons.append(f"{len(acct['known_technologies'])} known incumbent/technology record(s) tracked")

    # ------------------------------------------------------------------
    # 2. TIMING (0-100): Freshness-decayed buying situation strength
    # ------------------------------------------------------------------
    timing_reasons: list[str] = []
    timing_score = 0.0
    explicit_clusters = [c for c in clusters if c.representative["signal_class"] == "explicit_evaluation"]
    contextual_clusters = [c for c in clusters if c.representative["signal_class"] == "contextual_activity"]

    best_timed_strength = 0.0
    fresh_cluster_count = 0
    for c in clusters:
        rep = c.representative
        decay, age_days = timing_decay_factor(rep.get("published_at"), now=ref_now)
        rep["timing_decay"] = decay
        rep["age_days"] = age_days
        is_explicit = rep["signal_class"] == "explicit_evaluation"
        base_strength = 92.0 if is_explicit else 66.0
        # Penalize obviously generic single-liner posts
        low_txt = str(rep.get("raw_text") or "").lower()
        if any(gp in low_txt for gp in GENERIC_POST_PHRASES) and not is_explicit:
            base_strength *= 0.65
        timed_val = base_strength * decay
        if timed_val > best_timed_strength:
            best_timed_strength = timed_val
        if age_days is not None and age_days <= 45:
            fresh_cluster_count += 1

    if clusters:
        multi_fresh_bonus = min(18.0, max(0, fresh_cluster_count - 1) * 9.0)
        timing_score = min(100.0, best_timed_strength + multi_fresh_bonus)
        if explicit_clusters:
            timing_reasons.append(
                f"{len(explicit_clusters)} explicit evaluation / acute pain trigger(s)"
            )
        if contextual_clusters:
            timing_reasons.append(
                f"{len(contextual_clusters)} contextual hiring/technical/news trigger(s)"
            )
        if fresh_cluster_count > 0:
            timing_reasons.append(f"{fresh_cluster_count} signal cluster(s) within the past 45 days")
        else:
            timing_reasons.append("Signals are aged (>45 days) — timing score decayed accordingly")
    else:
        timing_reasons.append("No timed buying triggers observed yet")

    # ------------------------------------------------------------------
    # 3. EVIDENCE (0-100): Specificity, reliability & INDEPENDENT corroboration
    # ------------------------------------------------------------------
    evidence_reasons: list[str] = []
    evidence_score = 0.0
    if clusters:
        # Base specificity & reliability per cluster
        specificity_scores: list[float] = []
        for c in clusters:
            rep = c.representative
            conf = float(rep.get("confidence") or 0.5)
            verified_bonus = 8.0 if rep.get("quote_verified") else 0.0
            length_bonus = 10.0 if len(str(rep.get("raw_text") or "")) >= 120 else 3.0
            generic_penalty = (
                15.0
                if any(gp in str(rep.get("raw_text") or "").lower() for gp in GENERIC_POST_PHRASES)
                and rep["signal_class"] != "explicit_evaluation"
                else 0.0
            )
            spec = max(10.0, min(65.0, conf * 45.0 + verified_bonus + length_bonus - generic_penalty))
            specificity_scores.append(spec)

        best_spec = max(specificity_scores)
        # Independent corroboration across distinct clusters & distinct source types
        extra_clusters_bonus = min(18.0, max(0, independent_count - 1) * 9.0)
        distinct_source_bonus = (
            32.0
            if len(distinct_sources) >= 3
            else 22.0
            if len(distinct_sources) == 2
            else 0.0
        )
        evidence_score = min(100.0, best_spec + extra_clusters_bonus + distinct_source_bonus)

        if len(distinct_sources) >= 2:
            evidence_reasons.append(
                f"Corroborated across {len(distinct_sources)} independent sources ({', '.join(distinct_sources)})"
            )
        else:
            evidence_reasons.append(
                f"Single-source evidence ({distinct_sources[0]}); independent corroboration still needed"
            )
        if syndicated_collapsed > 0:
            evidence_reasons.append(
                f"Deduplicated {syndicated_collapsed} syndicated/reprinted cop{'y' if syndicated_collapsed == 1 else 'ies'} before counting corroboration"
            )
    else:
        evidence_reasons.append("No relevant supporting evidence stored yet")

    # ------------------------------------------------------------------
    # 4. ACCESS (0-100): Buying committee coverage, verification & intro routes
    # ------------------------------------------------------------------
    access_reasons: list[str] = []
    access_score = 0.0
    committee = ctx.get("buying_committee") or {}
    covered_roles: list[str] = list(committee.get("covered_roles") or [])
    verified_ppl = sum(
        1
        for p in stakeholders
        if str(p.get("affiliation_verification_status") or p.get("verification_status") or "") == "verified"
    )
    warm_routes = sum(
        1
        for p in stakeholders
        if str(p.get("evidence_relationship") or "") == "relationship_route" or p.get("intro_route_notes")
    )
    expressed_pain_ppl = sum(
        1 for p in stakeholders if str(p.get("evidence_relationship") or "") == "expressed_pain"
    )
    dm_count = sum(
        1
        for p in stakeholders
        if p.get("buying_role") in ("economic_buyer", "functional_owner")
        or DECISION_MAKER_RE.search(str(p.get("title") or ""))
    )
    champ_count = sum(
        1
        for p in stakeholders
        if p.get("buying_role") == "potential_champion"
        or CHAMPION_RE.search(str(p.get("title") or ""))
    )

    if stakeholders:
        # Reward distinct buying-committee role coverage + verified affiliations
        role_coverage_pts = min(45.0, len(covered_roles) * 14.0) if covered_roles else min(30.0, len(stakeholders) * 12.0)
        authority_pts = min(22.0, dm_count * 12.0 + champ_count * 8.0)
        verif_pts = min(15.0, verified_ppl * 6.0)
        expressed_pts = min(10.0, expressed_pain_ppl * 8.0)
        access_score = min(100.0, role_coverage_pts + authority_pts + verif_pts + expressed_pts)
        role_summary = f" covering {len(covered_roles)}/4 buying roles" if covered_roles else ""
        access_reasons.append(
            f"{len(stakeholders)} stakeholder(s) identified{role_summary} ({verified_ppl} verified affiliation)"
        )
        if warm_routes > 0:
            access_score = min(100.0, access_score + min(20.0, warm_routes * 15.0))
            access_reasons.append(f"{warm_routes} warm intro route(s) recorded")
    else:
        access_reasons.append("No identified stakeholders yet")

    if acct.get("existing_relationships"):
        access_score = min(100.0, access_score + 25.0)
        access_reasons.append("Existing relationship / warm route recorded")
    if acct.get("opportunity_context"):
        access_score = min(100.0, access_score + 10.0)
        access_reasons.append("Open opportunity context recorded")

    # ------------------------------------------------------------------
    # 5. DISQUALIFIERS (0-100 penalty): Contradictory / unattractive evidence
    # ------------------------------------------------------------------
    disqualifier_reasons: list[str] = []
    disqualifier_penalty = 0.0

    # Profile disqualifier checks
    if profile and profile.get("disqualifiers"):
        for dq in profile["disqualifiers"]:
            dq_clean = str(dq).strip().lower()
            if dq_clean and len(dq_clean) >= 3 and dq_clean in combined_blob:
                disqualifier_penalty = min(100.0, disqualifier_penalty + 35.0)
                disqualifier_reasons.append(f"Matched profile disqualifier: '{dq}'")

    # Dismissed negative signals
    off_target_dismissals = [
        n for n in negative_items if str(n.get("dismiss_reason") or "").lower() == "off-target company"
    ]
    if off_target_dismissals:
        disqualifier_penalty = min(100.0, disqualifier_penalty + 45.0)
        disqualifier_reasons.append(
            f"{len(off_target_dismissals)} signal(s) dismissed as 'Off-target company'"
        )

    other_dismissals = [
        n
        for n in negative_items
        if str(n.get("status") or "") == "dismissed" and n not in off_target_dismissals
    ]
    if other_dismissals and not clusters:
        disqualifier_penalty = min(100.0, disqualifier_penalty + 20.0)
        disqualifier_reasons.append(f"{len(other_dismissals)} signal(s) dismissed with no active evidence")

    if not disqualifier_reasons:
        disqualifier_reasons.append("No disqualifying conditions observed")

    # ------------------------------------------------------------------
    # Composite Priority Index (transparent weighted rule — NOT a probability)
    # ------------------------------------------------------------------
    pos_weight_sum = (
        eff_weights["fit"] + eff_weights["timing"] + eff_weights["evidence"] + eff_weights["access"]
    )
    weighted_pos = (
        eff_weights["fit"] * fit_score
        + eff_weights["timing"] * timing_score
        + eff_weights["evidence"] * evidence_score
        + eff_weights["access"] * access_score
    ) / max(0.0001, pos_weight_sum)
    raw_priority = weighted_pos - (eff_weights["disqualifiers"] * disqualifier_penalty)
    priority_score = round(max(0.0, min(100.0, raw_priority)), 1)

    # Sufficiency gate: return fewer recommendations when supporting evidence is insufficient
    insufficiency_reasons: list[str] = []
    if independent_count < 1:
        insufficiency_reasons.append("No corroborated relevant evidence observed yet")
    if evidence_score < 30.0:
        insufficiency_reasons.append(f"Evidence score ({evidence_score:.1f}) is below minimum threshold (30.0)")
    if priority_score < min_priority_score:
        insufficiency_reasons.append(
            f"Priority index ({priority_score:.1f}) is below recommendation floor ({min_priority_score:.1f})"
        )
    if disqualifier_penalty >= 65.0:
        insufficiency_reasons.append(
            f"High disqualifier penalty ({disqualifier_penalty:.1f}) excludes account from recommendations"
        )
    recommended = len(insufficiency_reasons) == 0

    top_reasons: list[str] = []
    for bucket in (evidence_reasons, timing_reasons, fit_reasons, access_reasons):
        if bucket and not bucket[0].startswith("No "):
            top_reasons.append(bucket[0])
    if disqualifier_penalty > 0:
        top_reasons.append(disqualifier_reasons[0])

    # Compare against prior snapshot to explain priority changes over time
    prev = _get_previous_snapshot(account_id, profile_id)
    delta_priority: Optional[float] = None
    change_reasons: list[str] = []
    if prev:
        delta_priority = round(priority_score - prev["priority_score"], 1)
        for label, cur_val, prev_val in (
            ("Fit", fit_score, prev["fit_score"]),
            ("Timing", timing_score, prev["timing_score"]),
            ("Evidence", evidence_score, prev["evidence_score"]),
            ("Access", access_score, prev["access_score"]),
        ):
            diff = round(cur_val - prev_val, 1)
            if abs(diff) >= 2.0:
                sign = "+" if diff > 0 else ""
                change_reasons.append(f"{label} {sign}{diff}")
        dq_diff = round(disqualifier_penalty - prev["disqualifier_penalty"], 1)
        if abs(dq_diff) >= 2.0:
            sign = "+" if dq_diff > 0 else ""
            change_reasons.append(f"Disqualifiers {sign}{dq_diff}")
        if not change_reasons:
            change_reasons.append("No material change since previous evaluation")

    result: dict[str, Any] = {
        "account_id": acct["id"],
        "account_uid": acct["account_uid"],
        "canonical_name": acct["canonical_name"],
        "domain": acct["domain"],
        "industry": acct["industry"],
        "territory": acct["territory"],
        "owner": acct["owner"],
        "priority_score": priority_score,
        "score_label": "Rule-based Priority Index (0–100, not a purchase probability)",
        "recommended": recommended,
        "insufficiency_reasons": insufficiency_reasons,
        "dimensions": {
            "fit": {"score": round(fit_score, 1), "weight": eff_weights["fit"], "reasons": fit_reasons},
            "timing": {"score": round(timing_score, 1), "weight": eff_weights["timing"], "reasons": timing_reasons},
            "evidence": {"score": round(evidence_score, 1), "weight": eff_weights["evidence"], "reasons": evidence_reasons},
            "access": {"score": round(access_score, 1), "weight": eff_weights["access"], "reasons": access_reasons},
            "disqualifiers": {
                "score": round(disqualifier_penalty, 1),
                "weight": eff_weights["disqualifiers"],
                "reasons": disqualifier_reasons,
            },
        },
        "independent_evidence_count": independent_count,
        "distinct_sources": distinct_sources,
        "syndicated_duplicates_collapsed": syndicated_collapsed,
        "explicit_evaluation_count": len(explicit_clusters),
        "contextual_activity_count": len(contextual_clusters),
        "research_uncertainty": {
            "level": uncertainty_level,
            "researched_sources": researched_sources,
            "failed_sources": failed_sources,
            "pending_sources": pending_sources,
            "coverage_ratio": round(coverage_ratio, 2),
        },
        "top_reasons": top_reasons,
        "previous_priority_score": prev["priority_score"] if prev else None,
        "delta_priority_score": delta_priority,
        "change_reasons": change_reasons,
        "last_researched_at": acct["last_researched_at"],
        "product_profile_id": profile_id,
    }

    if save_snapshot:
        _save_snapshot(account_id, profile_id, result)

    return result


def rank_account_priorities(
    *,
    product_profile_id: Optional[int] = None,
    weights: Optional[dict[str, float]] = None,
    limit: int = 10,
    min_priority_score: float = 35.0,
    save_snapshots: bool = False,
) -> dict[str, Any]:
    """
    Ranks all durable Book of Business accounts with explainable 5-dimension scores.
    Returns AT MOST `limit` recommended accounts (and fewer when supporting evidence is insufficient),
    plus a transparent list of insufficient-evidence / unresearched accounts.
    """
    profile = accounts_store.get_product_profile(product_profile_id) if product_profile_id else None
    eff_weights = _normalize_weights(weights)
    all_accounts = accounts_store.list_accounts(limit=500, offset=0)["items"]

    evaluated: list[dict[str, Any]] = []
    for acct in all_accounts:
        scored = score_account_priority(
            int(acct["id"]),
            profile=profile,
            weights=eff_weights,
            min_priority_score=min_priority_score,
            save_snapshot=save_snapshots,
        )
        if scored:
            evaluated.append(scored)

    evaluated.sort(
        key=lambda x: (
            1 if x["recommended"] else 0,
            x["priority_score"],
            x["dimensions"]["evidence"]["score"],
            x["independent_evidence_count"],
            -x["account_id"],
        ),
        reverse=True,
    )

    recommended = [e for e in evaluated if e["recommended"]][: max(1, min(50, limit))]
    insufficient = [e for e in evaluated if not e["recommended"]]

    return {
        "score_disclaimer": (
            "Rule-based Priority Index (0–100) using transparent weighted dimensions. "
            "Scores are NOT calibrated purchase probabilities."
        ),
        "weights": eff_weights,
        "product_profile": profile,
        "total_accounts_evaluated": len(evaluated),
        "recommended_count": len(recommended),
        "recommended": recommended,
        "insufficient_evidence_count": len(insufficient),
        "insufficient_evidence": insufficient,
    }


def build_account_brief(
    account_id: int,
    *,
    product_profile_id: Optional[int] = None,
    weights: Optional[dict[str, float]] = None,
) -> Optional[dict[str, Any]]:
    """
    Produces a fully sourced Account Brief for `account_id`:
    - Every factual statement is traceable to stored `evidence_ids` (or account record fields).
    - Every initiative / problem hypothesis is visibly labeled `HYPOTHESIS`.
    - Unknown budget, timeline, stakeholders, and incomplete sources are explicitly reported as unknowns.
    """
    ctx = _load_account_scoring_context(account_id)
    if not ctx:
        return None
    profile = accounts_store.get_product_profile(product_profile_id) if product_profile_id else None
    priority = score_account_priority(account_id, profile=profile, weights=weights, save_snapshot=False)
    if not priority:
        return None

    acct = ctx["account"]
    evidence_items = ctx["evidence_items"]
    stakeholders = ctx["stakeholders"]
    committee = ctx.get("buying_committee") or {
        "account_id": account_id,
        "account_name": acct["canonical_name"],
        "stakeholders": stakeholders,
        "missing_roles": [],
        "covered_roles": [],
        "expressed_pain_count": 0,
        "likely_owner_count": 0,
        "relationship_route_count": 0,
        "verified_affiliation_count": 0,
        "coverage_summary": "No stakeholders identified yet.",
        "last_research_run": None,
    }
    ref_now = datetime.now(timezone.utc)

    positive_items: list[dict[str, Any]] = []
    negative_items: list[dict[str, Any]] = []
    for item in evidence_items:
        sig_class = classify_signal_class(item)
        item["signal_class"] = sig_class
        if sig_class == "negative_or_noise":
            negative_items.append(item)
        else:
            positive_items.append(item)

    clusters, syndicated_collapsed = deduplicate_syndicated_evidence(positive_items)

    # 1. Company overview & fit (sourced to account record + evidence IDs)
    overview_facts: list[dict[str, Any]] = []
    desc_parts = [p for p in [acct.get("industry"), acct.get("company_size"), acct.get("geography")] if p]
    if desc_parts:
        overview_facts.append(
            {
                "statement": f"{acct['canonical_name']} operates in {' · '.join(desc_parts)}.",
                "source_type": "account_record",
                "evidence_ids": [],
            }
        )
    if acct.get("business_context"):
        overview_facts.append(
            {
                "statement": str(acct["business_context"]),
                "source_type": "account_record",
                "evidence_ids": [],
            }
        )
    if acct.get("known_technologies"):
        tech_names = ", ".join(str(t.get("name")) for t in acct["known_technologies"][:6] if t.get("name"))
        if tech_names:
            overview_facts.append(
                {
                    "statement": f"Tracked technologies / incumbents: {tech_names}.",
                    "source_type": "account_record",
                    "evidence_ids": [],
                }
            )
    for reason in priority["dimensions"]["fit"]["reasons"]:
        overview_facts.append(
            {
                "statement": reason,
                "source_type": "evidence_derived" if clusters else "account_record",
                "evidence_ids": [c.representative["evidence_id"] for c in clusters[:5]],
            }
        )

    # 2. Initiative / Problem Hypotheses (VISIBLY LABELED "HYPOTHESIS")
    initiative_hypotheses: list[dict[str, Any]] = []
    if clusters:
        by_type: dict[str, list[EvidenceCluster]] = {}
        for c in clusters:
            st = str(c.representative.get("signal_type") or "Operational Initiative")
            by_type.setdefault(st, []).append(c)

        for sig_type, grp in by_type.items():
            ev_ids = [eid for cl in grp for eid in cl.evidence_ids]
            sources = sorted({cl.representative["source"] for cl in grp})
            rep = grp[0].representative
            sig_cls = rep["signal_class"]
            framing = (
                "Active buying / workflow pain hypothesis"
                if sig_cls == "explicit_evaluation"
                else "Contextual initiative hypothesis (requires discovery validation)"
            )
            initiative_hypotheses.append(
                {
                    "label": "HYPOTHESIS",
                    "title": f"{sig_type} at {acct['canonical_name']}",
                    "hypothesis": (
                        f"{framing}: {rep.get('reasoning') or rep.get('title') or rep.get('evidence_quote')}. "
                        f"Backed by {len(grp)} independent evidence cluster(s) across {', '.join(sources)}."
                    ),
                    "signal_class": sig_cls,
                    "supporting_evidence_ids": ev_ids,
                    "sources": sources,
                }
            )
    else:
        initiative_hypotheses.append(
            {
                "label": "HYPOTHESIS",
                "title": "No validated initiative hypothesis yet",
                "hypothesis": (
                    "Insufficient evidence to formulate a grounded buying hypothesis. "
                    "Complete multi-source research before initiating outreach."
                ),
                "signal_class": "insufficient_evidence",
                "supporting_evidence_ids": [],
                "sources": [],
            }
        )

    # 3. Why Now (timed triggers with dates, age, and URLs)
    why_now: list[dict[str, Any]] = []
    for c in clusters[:6]:
        rep = c.representative
        decay, age_days = timing_decay_factor(rep.get("published_at"), now=ref_now)
        why_now.append(
            {
                "evidence_id": rep["evidence_id"],
                "source": rep["source"],
                "signal_class": rep["signal_class"],
                "signal_type": rep["signal_type"],
                "published_at": rep.get("published_at"),
                "age_days": age_days,
                "recency_weight": decay,
                "statement": rep.get("title") or rep.get("evidence_quote")[:160],
                "source_url": rep["source_url"],
            }
        )

    # 4. Supporting Evidence (deduplicated primary items with dates & links)
    supporting_evidence: list[dict[str, Any]] = []
    for c in clusters:
        rep = c.representative
        supporting_evidence.append(
            {
                "evidence_id": rep["evidence_id"],
                "source": rep["source"],
                "scope": rep["scope"],
                "activity_type": rep["activity_type"],
                "signal_class": rep["signal_class"],
                "title": rep.get("title"),
                "quote": rep.get("evidence_quote") or rep["raw_text"][:220],
                "quote_verified": bool(rep.get("quote_verified", True)),
                "published_at": rep.get("published_at"),
                "retrieved_at": rep.get("retrieved_at"),
                "source_url": rep["source_url"],
                "confidence": round(float(rep.get("confidence") or 0.0), 2),
                "syndicated_copies_collapsed": c.syndicated_copies_collapsed,
                "collapsed_evidence_ids": c.evidence_ids[1:],
            }
        )

    # 5. Contrary Evidence & Explicit Unknowns (budget MUST remain unknown unless evidenced!)
    contrary_evidence: list[dict[str, Any]] = []
    for dq_reason in priority["dimensions"]["disqualifiers"]["reasons"]:
        if not dq_reason.startswith("No "):
            contrary_evidence.append(
                {"type": "disqualifier", "statement": dq_reason, "evidence_ids": []}
            )
    for neg in negative_items[:5]:
        contrary_evidence.append(
            {
                "type": "dismissed_or_negative",
                "statement": (
                    f"{neg.get('signal_type')}: {neg.get('dismiss_reason') or neg.get('reasoning') or 'Marked non-relevant'}"
                ),
                "evidence_ids": [neg["evidence_id"]],
                "source_url": neg.get("source_url"),
            }
        )

    unknowns: list[dict[str, Any]] = []
    all_pos_text = " ".join(str(c.representative.get("raw_text") or "") for c in clusters)
    if not BUDGET_EVIDENCE_RE.search(all_pos_text):
        unknowns.append(
            {
                "topic": "Budget",
                "status": "unknown",
                "detail": "Unknown — no verified budget allocation, funding amount, or spend authority evidence observed.",
            }
        )
    if not any(
        re.search(r"\b(q[1-4]\s*202\d|by\s+(?:end\s+of|january|february|march|april|may|june|july|august|september|october|november|december)|deadline|go-live)\b", str(c.representative.get("raw_text") or ""), re.IGNORECASE)
        for c in clusters
    ):
        unknowns.append(
            {
                "topic": "Decision Timeline",
                "status": "unknown",
                "detail": "Unknown — no explicit target go-live date or evaluation deadline verified in evidence.",
            }
        )
    missing_srcs = (
        priority["research_uncertainty"]["pending_sources"]
        + priority["research_uncertainty"]["failed_sources"]
    )
    if missing_srcs:
        unknowns.append(
            {
                "topic": "Research Coverage Gaps",
                "status": "unknown",
                "detail": f"Incomplete coverage on {len(missing_srcs)} source(s): {', '.join(missing_srcs)}. Treated as uncertainty, not poor fit.",
            }
        )
    missing_bc_roles = committee.get("missing_roles") or []
    if missing_bc_roles:
        role_labels = ", ".join(str(m.get("label") or m.get("role")) for m in missing_bc_roles)
        unknowns.append(
            {
                "topic": "Buying Committee Coverage Gaps",
                "status": "unknown",
                "detail": f"Missing supported stakeholders for {len(missing_bc_roles)} role(s): {role_labels}. Run stakeholder discovery or identify warm intros.",
            }
        )

    # 6. Suggested Discovery Questions
    discovery_questions: list[str] = []
    if clusters:
        top_title = clusters[0].representative.get("title") or clusters[0].representative.get("signal_type")
        discovery_questions.append(
            f"We noticed public activity around '{top_title}' — is that tied to a funded near-term initiative or still exploratory?"
        )
    if acct.get("known_technologies"):
        tech0 = acct["known_technologies"][0].get("name")
        if tech0:
            discovery_questions.append(
                f"How is your team handling integration or manual workflow gaps around {tech0} today?"
            )
    discovery_questions.append(
        "Who owns the operational bottleneck day-to-day versus who signs off on budget and architecture?"
    )
    if profile and profile.get("implementation_constraints"):
        discovery_questions.append(
            f"Are there technical or rollout constraints (such as {profile['implementation_constraints'][0]}) we should account for early?"
        )

    # 7. Recommended Next Research or Outreach Action
    if not priority["recommended"]:
        if missing_srcs:
            next_action = (
                f"Research Action: Run missing/failed sources ({', '.join(missing_srcs[:4])}) to gather "
                f"independent corroboration before investing in outreach."
            )
        else:
            next_action = (
                "Research Action: Monitor account for stronger buying triggers; current evidence is insufficient for outbound outreach."
            )
    elif not stakeholders:
        next_action = (
            "Stakeholder Research Action: Evidence supports prioritizing this account, but no buying-committee contacts "
            "are identified yet. Run Buying Committee Discovery to identify the functional owner, champion, and economic buyer."
        )
    else:
        lead_person = stakeholders[0]
        rel_label = lead_person.get("evidence_relationship_label") or "Stakeholder"
        proof_hint = (
            f" Reference proof point: {profile['approved_proof_points'][0]}."
            if profile and profile.get("approved_proof_points")
            else ""
        )
        ev_ref = (
            f" grounded in Evidence #{clusters[0].representative['evidence_id']} ({clusters[0].representative['source']})"
            if clusters
            else ""
        )
        gap_hint = (
            f" Still need coverage for: {', '.join(str(m.get('label')) for m in missing_bc_roles[:2])}."
            if missing_bc_roles
            else ""
        )
        next_action = (
            f"Outreach Action: Engage {lead_person['full_name']} ({lead_person.get('title') or 'Stakeholder'} · {rel_label})"
            f"{ev_ref}.{proof_hint}{gap_hint}"
        )

    return {
        "account": {
            "id": acct["id"],
            "account_uid": acct["account_uid"],
            "canonical_name": acct["canonical_name"],
            "domain": acct["domain"],
            "industry": acct["industry"],
            "company_size": acct["company_size"],
            "geography": acct["geography"],
            "owner": acct["owner"],
            "territory": acct["territory"],
        },
        "product_profile": profile,
        "priority": priority,
        "company_overview_and_fit": overview_facts,
        "initiative_hypotheses": initiative_hypotheses,
        "why_now": why_now,
        "supporting_evidence": supporting_evidence,
        "syndicated_duplicates_collapsed": syndicated_collapsed,
        "contrary_evidence": contrary_evidence,
        "unknowns": unknowns,
        "stakeholders": stakeholders,
        "buying_committee": committee,
        "suggested_discovery_questions": discovery_questions,
        "recommended_next_action": next_action,
        "generated_at": utc_now_iso(),
    }
