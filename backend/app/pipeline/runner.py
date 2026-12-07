"""5-Stage Multi-Source Pain-First Pipeline Orchestrator for signal-watch."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from app import db
from app.config import (
    DEFAULT_MAX_AGE_DAYS,
    DEFAULT_MAX_COMMENTS_PER_POST,
    DEFAULT_MAX_POSTS_PER_QUERY,
    DEFAULT_SOURCES,
    ENRICH_CONFIDENCE_THRESHOLD,
)
from app.pipeline.classifier import classify_activities
from app.pipeline.enricher import enrich_winner_profiles
from app.pipeline.filter import filter_activities
from app.pipeline.pain_queries import generate_pain_query_plan
from app.schemas import RawSignalItem
from app.sources import (
    collect_github_signals,
    collect_job_signals,
    collect_linkedin_signals,
    collect_news_and_blog_signals,
    collect_sec_and_earnings_signals,
    collect_talk_signals,
)

logger = logging.getLogger("signal_watch.pipeline")


def _person_contact_key(item: RawSignalItem, inferred_company: Optional[str] = None) -> str:
    if item.linkedin_url and item.linkedin_url.strip():
        return f"url:{item.linkedin_url.strip().lower()}"
    name_key = (item.contact_name or "unknown").strip().lower()
    comp_key = (inferred_company or item.author_company or item.target_account or "").strip().lower()
    return f"person:{name_key}|{comp_key}"


def _build_backed_in_contacts(
    items: list[RawSignalItem],
    scored_by_urn: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """
    Aggregates unique contacts from `scope == "person"` items (LinkedIn + Conference Talks),
    backing into each contact's best inferred title, company, and buyer persona fit.
    Returns (ordered_contact_payloads, urn_to_contact_key).
    """
    by_key: dict[str, dict[str, Any]] = {}
    best_score_by_key: dict[str, float] = {}
    urn_to_key: dict[str, str] = {}

    for act in items:
        if act.scope != "person":
            continue
        ev = scored_by_urn.get(act.urn, {})
        conf = float(ev.get("confidence", 0.0))
        is_rel = bool(ev.get("is_relevant", False))
        rank_score = (1.0 if is_rel else 0.0) + conf

        inferred_title = (ev.get("inferred_title") or act.contact_title or "Technology Leader").strip()
        inferred_company = (
            (ev.get("inferred_company") or act.author_company or act.target_account or "").strip()
            or None
        )
        key = _person_contact_key(act, inferred_company)
        urn_to_key[act.urn] = key

        role_fit = ev.get("author_role_fit") or "Unknown"
        location = (act.author_location or "").strip() or None
        snippet = (act.author_headline or "").strip() or None

        if key not in by_key or rank_score > best_score_by_key[key]:
            best_score_by_key[key] = rank_score
            existing_url = by_key.get(key, {}).get("linkedin_url") or ""
            by_key[key] = {
                "_key": key,
                "name": act.contact_name or "Speaker / Author",
                "title": inferred_title,
                "company": inferred_company,
                "location": location,
                "persona_fit": role_fit,
                "linkedin_url": act.linkedin_url or existing_url,
                "snippet": snippet,
                "enriched": False,
            }

    ordered_keys = sorted(by_key.keys(), key=lambda k: best_score_by_key[k], reverse=True)
    return [by_key[k] for k in ordered_keys], urn_to_key


async def run_scan_pipeline(
    scan_id: int,
    *,
    sources: Optional[list[str]] = None,
    github_orgs: Optional[dict[str, str]] = None,
    max_posts_per_query: int = DEFAULT_MAX_POSTS_PER_QUERY,
    max_comments_per_post: int = DEFAULT_MAX_COMMENTS_PER_POST,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    include_comments: bool = True,
    enrich_winners: bool = False,
) -> dict[str, Any]:
    """
    Executes the 5-stage Multi-Source Pain-First pipeline for `scan_id`:
      1. generating_pain_queries — Gemini builds queries, keywords, negative personas & fuzzy company names
      2. searching_posts         — Parallel fan-out across enabled collectors (fault-isolated)
      3. filtering_noise         — URN dedup, recency, target-company gate, negative-persona gate, fluff & vendor filter
      4. scoring_signals         — Gemini scores pain + backs into personas with comment-only & anti-cliche guards
      5. enriching_winners       — Optional Apify profile enrichment for high-intent LinkedIn winners (>= 0.75)
    """
    scan = db.get_scan(scan_id)
    if not scan:
        raise ValueError(f"Scan {scan_id} not found.")

    account_name: str = scan["account_name"]
    target_accounts: list[str] = list(scan.get("target_accounts") or [])
    territory_or_focus: str | None = scan.get("territory_or_focus")
    enabled_sources: list[str] = list(sources or scan.get("enabled_sources") or DEFAULT_SOURCES)
    pitch_or_pain: str = scan["pitch_or_pain"]
    is_mock: bool = scan["mode"] == "mock"
    should_enrich: bool = bool(enrich_winners or scan.get("enrich_winners"))
    stats: dict[str, Any] = dict(scan.get("stats") or {})

    try:
        # ------------------------------------------------------------------
        # Stage 1: Generating Pain Queries, Account Keywords & Fuzzy Companies
        # ------------------------------------------------------------------
        db.update_scan_progress(
            scan_id,
            status="running",
            current_step="generating_pain_queries",
            step_detail="Translating pitch/pain into multi-source search queries & persona guardrails...",
        )

        def on_stage1_progress(msg: str) -> None:
            db.update_scan_progress(scan_id, step_detail=msg)

        plan, gemini_plan_calls = await generate_pain_query_plan(
            pitch_or_pain,
            target_accounts=target_accounts,
            territory_or_focus=territory_or_focus,
            allow_fallback=is_mock,
            progress_cb=on_stage1_progress,
        )
        resolved_accounts = plan.resolved_companies or target_accounts
        stats["gemini_requests"] = stats.get("gemini_requests", 0) + gemini_plan_calls
        stats["search_queries_run"] = len(plan.search_queries)
        db.update_scan_progress(
            scan_id,
            search_queries=plan.search_queries,
            target_titles=plan.ideal_personas,
            pain_indicators=plan.pain_indicators,
            target_accounts=resolved_accounts,
            stats=stats,
            step_detail=(
                f"Generated {len(plan.search_queries)} pain queries"
                + (f" & resolved {len(resolved_accounts)} company name(s)" if resolved_accounts else "")
            ),
        )
        target_accounts = resolved_accounts

        # ------------------------------------------------------------------
        # Stage 2: Parallel Multi-Source Signal Collection (Fault-Isolated)
        # ------------------------------------------------------------------
        db.update_scan_progress(
            scan_id,
            current_step="searching_posts",
            step_detail=f"Collecting signals from {len(enabled_sources)} source(s): {', '.join(enabled_sources)}...",
        )

        def on_collect_progress(msg: str) -> None:
            db.update_scan_progress(scan_id, step_detail=msg)

        collector_tasks: list[tuple[str, Any]] = []
        for src in enabled_sources:
            if src == "linkedin":
                collector_tasks.append(
                    (
                        "linkedin",
                        collect_linkedin_signals(
                            search_queries=plan.search_queries,
                            target_accounts=target_accounts,
                            max_posts_per_query=max_posts_per_query,
                            max_age_days=max_age_days,
                            include_comments=include_comments,
                            max_comments_per_post=max_comments_per_post,
                            mock=is_mock,
                            progress_cb=on_collect_progress,
                        ),
                    )
                )
            elif src == "jobs":
                collector_tasks.append(
                    (
                        "jobs",
                        collect_job_signals(
                            target_accounts=target_accounts,
                            pain_keywords=plan.account_signal_keywords,
                            max_age_days=max_age_days,
                            mock=is_mock,
                            progress_cb=on_collect_progress,
                        ),
                    )
                )
            elif src == "news_blogs":
                collector_tasks.append(
                    (
                        "news_blogs",
                        collect_news_and_blog_signals(
                            target_accounts=target_accounts,
                            pain_keywords=plan.account_signal_keywords,
                            max_age_days=max_age_days,
                            mock=is_mock,
                            progress_cb=on_collect_progress,
                        ),
                    )
                )
            elif src == "sec_edgar":
                collector_tasks.append(
                    (
                        "sec_edgar",
                        collect_sec_and_earnings_signals(
                            target_accounts=target_accounts,
                            pain_keywords=plan.account_signal_keywords,
                            max_age_days=max_age_days,
                            mock=is_mock,
                            progress_cb=on_collect_progress,
                        ),
                    )
                )
            elif src == "talks":
                collector_tasks.append(
                    (
                        "talks",
                        collect_talk_signals(
                            target_accounts=target_accounts,
                            pain_keywords=plan.account_signal_keywords,
                            max_age_days=max_age_days,
                            mock=is_mock,
                            progress_cb=on_collect_progress,
                        ),
                    )
                )
            elif src == "github":
                collector_tasks.append(
                    (
                        "github",
                        collect_github_signals(
                            target_accounts=target_accounts,
                            github_orgs=github_orgs,
                            max_age_days=max_age_days,
                            mock=is_mock,
                            progress_cb=on_collect_progress,
                        ),
                    )
                )

        raw_results = await asyncio.gather(
            *(coro for _, coro in collector_tasks),
            return_exceptions=True,
        )

        raw_items: list[RawSignalItem] = []
        source_counts: dict[str, int] = {}
        source_errors: dict[str, str] = {}

        for (src_name, _), outcome in zip(collector_tasks, raw_results):
            if isinstance(outcome, Exception):
                logger.warning("Source %s failed for scan %s: %s", src_name, scan_id, outcome)
                source_counts[src_name] = 0
                source_errors[src_name] = str(outcome)
                continue
            items_found, telemetry = outcome
            raw_items.extend(items_found)
            source_counts[src_name] = len(items_found)
            if telemetry.get("skipped"):
                source_errors[src_name] = str(telemetry["skipped"])
            stats["posts_scraped"] = stats.get("posts_scraped", 0) + int(telemetry.get("posts_scraped", 0))
            stats["comments_scraped"] = stats.get("comments_scraped", 0) + int(telemetry.get("comments_scraped", 0))
            stats["apify_actor_runs"] = stats.get("apify_actor_runs", 0) + int(telemetry.get("apify_actor_runs", 0))
            stats["serper_requests"] = stats.get("serper_requests", 0) + int(telemetry.get("serper_requests", 0))
            stats["sec_requests"] = stats.get("sec_requests", 0) + int(telemetry.get("sec_requests", 0))
            stats["github_requests"] = stats.get("github_requests", 0) + int(telemetry.get("github_requests", 0))

        # Fail scan only if EVERY enabled source raised a hard exception and 0 items were found
        if not raw_items and collector_tasks and all(isinstance(r, Exception) for r in raw_results):
            first_err = next(r for r in raw_results if isinstance(r, Exception))
            raise first_err

        stats["source_counts"] = source_counts
        stats["source_errors"] = source_errors
        stats["activities_scraped"] = len(raw_items)
        summary_parts = [f"{k}:{v}" for k, v in source_counts.items()]
        db.update_scan_progress(
            scan_id,
            stats=stats,
            step_detail=f"Collected {len(raw_items)} raw item(s) ({', '.join(summary_parts)})",
        )

        # ------------------------------------------------------------------
        # Stage 3: Deterministic Precision Gate (Company, Persona, Fluff, Vendor)
        # ------------------------------------------------------------------
        db.update_scan_progress(
            scan_id,
            current_step="filtering_noise",
            step_detail="Filtering off-target companies, sales personas, fluff & vendor pitches...",
        )
        if is_mock:
            existing_urns: set[str] = set()
        else:
            existing_urns = db.get_existing_activity_urns([a.urn for a in raw_items])

        filter_res = filter_activities(
            raw_items,
            existing_urns=existing_urns,
            max_age_days=max_age_days,
            exclude_vendor_terms=plan.exclude_vendor_terms,
            target_accounts=target_accounts,
            excluded_persona_keywords=plan.excluded_persona_keywords,
            ideal_personas=plan.ideal_personas,
        )
        stats["duplicates_dropped"] = filter_res.duplicates_dropped
        stats["stale_dropped"] = filter_res.stale_dropped
        stats["noise_dropped"] = filter_res.noise_dropped
        stats["vendors_dropped"] = filter_res.vendors_dropped
        stats["off_target_dropped"] = filter_res.off_target_dropped
        stats["persona_dropped"] = filter_res.persona_dropped
        stats["activities_passed_filter"] = len(filter_res.passed_for_scoring)
        db.update_scan_progress(
            scan_id,
            stats=stats,
            step_detail=(
                f"{len(filter_res.passed_for_scoring)} survived "
                f"(cut {filter_res.off_target_dropped} off-target, {filter_res.persona_dropped} persona, "
                f"{filter_res.noise_dropped} fluff, {filter_res.vendors_dropped} vendor, "
                f"{filter_res.duplicates_dropped} dup)"
            ),
        )

        # ------------------------------------------------------------------
        # Stage 4: Semantic Scoring + Persona Back-In + Outreach Guard
        # ------------------------------------------------------------------
        db.update_scan_progress(
            scan_id,
            current_step="scoring_signals",
            step_detail=(
                f"Scoring {len(filter_res.passed_for_scoring)} multi-source item(s) "
                "and backing into buyer personas..."
            ),
        )

        def on_score_progress(msg: str) -> None:
            db.update_scan_progress(scan_id, step_detail=msg)

        scored_signals, gemini_score_calls = await classify_activities(
            filter_res.passed_for_scoring,
            account_name=account_name,
            pitch_or_pain=pitch_or_pain,
            pain_indicators=plan.pain_indicators,
            ideal_personas=plan.ideal_personas,
            target_accounts=target_accounts,
            territory_or_focus=territory_or_focus,
            allow_mock_fallback=is_mock,
            progress_cb=on_score_progress,
        )
        scored_by_urn = {s["activity_urn"]: s for s in scored_signals}

        # Persist real humans (`scope == "person"`) into `contacts`; keep `account` triggers contact-free
        contact_payloads, urn_to_ckey = _build_backed_in_contacts(
            filter_res.passed_for_scoring, scored_by_urn
        )
        key_order = [c.pop("_key") for c in contact_payloads]
        saved_contacts = db.insert_contacts(scan_id, contact_payloads)
        contact_id_by_key = {k: c["id"] for k, c in zip(key_order, saved_contacts)}

        activities_to_store = []
        for item in filter_res.passed_for_scoring:
            cid = contact_id_by_key.get(urn_to_ckey.get(item.urn, "")) if item.scope == "person" else None
            ev = scored_by_urn.get(item.urn, {})
            resolved_acct = (
                item.target_account
                or ev.get("inferred_company")
                or item.author_company
                or account_name
            )
            activities_to_store.append(
                {
                    "urn": item.urn,
                    "contact_id": cid,
                    "source": item.source,
                    "scope": item.scope,
                    "account_name": resolved_acct,
                    "item_title": item.title or None,
                    "activity_type": item.activity_type,
                    "text": item.text,
                    "parent_post_text": item.parent_post_text,
                    "post_url": item.post_url,
                    "published_at": item.published_at,
                }
            )
        db.upsert_activities(activities_to_store, update_contact_on_conflict=is_mock)
        db.insert_signals(scan_id, scored_signals)

        high_intent_signals = [
            s
            for s in scored_signals
            if s.get("is_relevant") and float(s.get("confidence", 0.0)) >= ENRICH_CONFIDENCE_THRESHOLD
        ]
        stats["gemini_requests"] = stats.get("gemini_requests", 0) + gemini_score_calls
        stats["profiles_discovered"] = len(saved_contacts)
        stats["signals_scored"] = len(scored_signals)
        stats["high_intent_signals"] = len(high_intent_signals)
        db.update_scan_progress(
            scan_id,
            stats=stats,
            step_detail=(
                f"Scored {len(scored_signals)} item(s) — {len(high_intent_signals)} high-intent signal(s) "
                f"across {len(saved_contacts)} person contact(s)"
            ),
        )

        # ------------------------------------------------------------------
        # Stage 5: Optional Winner Profile Enrichment (LinkedIn winners only)
        # ------------------------------------------------------------------
        if should_enrich and high_intent_signals:
            winner_urns = {s["activity_urn"] for s in high_intent_signals if s.get("scope") == "person"}
            winner_urls = {
                item.linkedin_url.lower()
                for item in filter_res.passed_for_scoring
                if item.urn in winner_urns and item.linkedin_url
            }
            winner_contacts = [
                c for c in saved_contacts if c.get("linkedin_url") and c["linkedin_url"].lower() in winner_urls
            ]
            if winner_contacts:
                db.update_scan_progress(
                    scan_id,
                    current_step="enriching_winners",
                    step_detail=f"Enriching {len(winner_contacts)} high-intent LinkedIn winner(s)...",
                )

                def on_enrich_progress(msg: str) -> None:
                    db.update_scan_progress(scan_id, step_detail=msg)

                enrichments, enrich_runs = await enrich_winner_profiles(
                    winner_contacts,
                    mock=is_mock,
                    progress_cb=on_enrich_progress,
                )
                for lower_url, fields in enrichments.items():
                    db.update_contact_enrichment(
                        scan_id,
                        lower_url,
                        title=fields.get("title"),
                        company=fields.get("company"),
                        location=fields.get("location"),
                        snippet=fields.get("snippet"),
                        enriched=True,
                    )
                stats["apify_actor_runs"] = stats.get("apify_actor_runs", 0) + enrich_runs
                stats["winners_enriched"] = len(enrichments)
            else:
                stats["winners_enriched"] = 0
        else:
            stats["winners_enriched"] = 0

        db.update_scan_progress(
            scan_id,
            status="completed",
            current_step="completed",
            step_detail=(
                f"Completed — surfaced {len(high_intent_signals)} high-intent signal(s) "
                f"across {len(enabled_sources)} source(s)"
            ),
            stats=stats,
        )
        return db.get_scan(scan_id) or {}

    except Exception as exc:
        err_msg = str(exc).strip() or f"{type(exc).__name__}"
        logger.exception("Scan %s failed: %s", scan_id, err_msg)
        db.update_scan_progress(
            scan_id,
            status="failed",
            step_detail="Pipeline stopped due to error",
            stats=stats,
            error_message=err_msg,
        )
        return db.get_scan(scan_id) or {}
