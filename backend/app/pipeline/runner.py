"""5-Stage Multi-Source Pain-First Pipeline Orchestrator with Partial Status & Targeted Retries."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from app import accounts as accounts_store
from app import db
from app.config import (
    DEFAULT_MAX_AGE_DAYS,
    DEFAULT_MAX_COMMENTS_PER_POST,
    DEFAULT_MAX_POSTS_PER_QUERY,
    DEFAULT_SOURCES,
    ENRICH_CONFIDENCE_THRESHOLD,
    SCORING_VERSION,
    estimate_scan_cost_usd,
)
from app.pipeline.apify_client import ScanCancelledError
from app.pipeline.classifier import classify_activities
from app.pipeline.enricher import enrich_winner_profiles
from app.pipeline.filter import filter_activities
from app.pipeline.pain_queries import generate_pain_query_plan
from app.schemas import PainQueryPlan, RawSignalItem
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


async def _collect_sources(
    *,
    sources_to_run: list[str],
    plan: PainQueryPlan,
    target_accounts: list[str],
    github_orgs: Optional[dict[str, str]],
    max_posts_per_query: int,
    max_comments_per_post: int,
    max_age_days: int,
    include_comments: bool,
    is_mock: bool,
    progress_cb: Any,
    existing_provider_runs: Optional[dict[str, Any]] = None,
    on_provider_run: Optional[Any] = None,
    cancel_check: Optional[Any] = None,
) -> tuple[list[RawSignalItem], dict[str, dict[str, Any]], dict[str, int]]:
    """
    Runs the requested collectors concurrently with per-source fault isolation,
    preserving collector warnings and clearly distinguishing:
    - `succeeded`: collector ran cleanly and returned >= 1 item
    - `empty`: collector ran cleanly with 0 findings (NOT a failure)
    - `skipped`: collector intentionally skipped (e.g. missing optional key or no target accounts)
    - `failed`: collector raised an exception
    """
    collector_tasks: list[tuple[str, Any]] = []
    for src in sources_to_run:
        if src == "linkedin":
            li_kwargs: dict[str, Any] = {
                "search_queries": plan.search_queries,
                "target_accounts": target_accounts,
                "max_posts_per_query": max_posts_per_query,
                "max_age_days": max_age_days,
                "include_comments": include_comments,
                "max_comments_per_post": max_comments_per_post,
                "mock": is_mock,
                "progress_cb": progress_cb,
            }
            if existing_provider_runs is not None:
                li_kwargs["existing_provider_runs"] = existing_provider_runs
            if on_provider_run is not None:
                li_kwargs["on_provider_run"] = on_provider_run
            if cancel_check is not None:
                li_kwargs["cancel_check"] = cancel_check
            collector_tasks.append(("linkedin", collect_linkedin_signals(**li_kwargs)))
        elif src == "jobs":
            collector_tasks.append(
                (
                    "jobs",
                    collect_job_signals(
                        target_accounts=target_accounts,
                        pain_keywords=plan.account_signal_keywords,
                        max_age_days=max_age_days,
                        mock=is_mock,
                        progress_cb=progress_cb,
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
                        progress_cb=progress_cb,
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
                        progress_cb=progress_cb,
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
                        progress_cb=progress_cb,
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
                        progress_cb=progress_cb,
                    ),
                )
            )

    raw_results = await asyncio.gather(
        *(coro for _, coro in collector_tasks),
        return_exceptions=True,
    )

    raw_items: list[RawSignalItem] = []
    source_results: dict[str, dict[str, Any]] = {}
    telemetry_totals = {
        "posts_scraped": 0,
        "comments_scraped": 0,
        "apify_actor_runs": 0,
        "serper_requests": 0,
        "sec_requests": 0,
        "github_requests": 0,
    }

    for (src_name, _), outcome in zip(collector_tasks, raw_results):
        if isinstance(outcome, ScanCancelledError):
            raise outcome
        if isinstance(outcome, Exception):
            err_text = str(outcome).strip() or type(outcome).__name__
            logger.warning("Source %s failed: %s", src_name, err_text)
            source_results[src_name] = {
                "status": "failed",
                "items_collected": 0,
                "warnings": [],
                "error": err_text,
            }
            continue

        items_found, telemetry = outcome
        warnings = [str(w) for w in (telemetry.get("warnings") or []) if str(w).strip()]
        skipped_reason = str(telemetry.get("skipped") or "").strip() or None

        if skipped_reason:
            src_status = "skipped"
        elif len(items_found) > 0:
            src_status = "succeeded"
        else:
            src_status = "empty"

        source_results[src_name] = {
            "status": src_status,
            "items_collected": len(items_found),
            "warnings": warnings,
            "error": skipped_reason,
        }
        raw_items.extend(items_found)
        for key in telemetry_totals:
            telemetry_totals[key] += int(telemetry.get(key, 0))

    return raw_items, source_results, telemetry_totals


def _compute_final_scan_outcome(
    enabled_sources: list[str],
    source_results: dict[str, dict[str, Any]],
    *,
    high_intent_count: int,
    total_scored: int,
) -> tuple[str, str, Optional[str]]:
    """
    Distinguishes:
    - `failed`: ALL enabled sources failed
    - `partial`: SOME enabled sources failed while at least one succeeded/empty/skipped
    - `completed`: ZERO sources failed (clearly noting 0 findings vs surfaced signals)
    Returns (scan_status, step_detail, error_message).
    """
    failed_sources = [
        s for s in enabled_sources if (source_results.get(s) or {}).get("status") == "failed"
    ]
    warning_sources = [
        s for s in enabled_sources if (source_results.get(s) or {}).get("warnings")
    ]
    non_failed_sources = [s for s in enabled_sources if s not in failed_sources]

    if failed_sources and not non_failed_sources:
        first_err = (source_results.get(failed_sources[0]) or {}).get("error") or "All sources failed"
        return (
            "failed",
            f"All {len(failed_sources)} source(s) failed ({', '.join(failed_sources)})",
            first_err,
        )

    if failed_sources:
        err_parts = [
            f"{s}: {(source_results.get(s) or {}).get('error') or 'failed'}"
            for s in failed_sources
        ]
        detail = (
            f"Partial completion — surfaced {high_intent_count} high-intent signal(s); "
            f"{len(failed_sources)} source(s) failed ({', '.join(failed_sources)})"
        )
        return "partial", detail, "; ".join(err_parts)

    if total_scored == 0:
        detail = f"Completed — no matching findings across {len(enabled_sources)} source(s)"
    else:
        detail = (
            f"Completed — surfaced {high_intent_count} high-intent signal(s) "
            f"across {len(enabled_sources)} source(s)"
        )
    if warning_sources:
        detail += f" ({len(warning_sources)} source warning(s))"
    return "completed", detail, ""


def _sync_stats_from_source_results(
    stats: dict[str, Any],
    source_results: dict[str, dict[str, Any]],
) -> None:
    stats["source_results"] = source_results
    stats["source_counts"] = {
        k: int(v.get("items_collected", 0)) for k, v in source_results.items()
    }
    stats["source_errors"] = {
        k: str(v["error"])
        for k, v in source_results.items()
        if v.get("status") in ("failed", "skipped") and v.get("error")
    }
    stats["source_warnings"] = {
        k: list(v["warnings"])
        for k, v in source_results.items()
        if v.get("warnings")
    }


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
    Executes the 5-stage Multi-Source Pain-First pipeline for `scan_id`,
    preserving collector warnings and surfacing `partial` completion when some
    sources succeed and others fail.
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
    scoring_version: str = str(scan.get("scoring_version") or SCORING_VERSION)
    pitch_fp: str = db.compute_pitch_fingerprint(pitch_or_pain)
    stats: dict[str, Any] = dict(scan.get("stats") or {})
    existing_provider_runs: dict[str, Any] = dict(scan.get("provider_runs") or {})

    def _check_cancel() -> None:
        if db.is_scan_cancel_requested(scan_id):
            raise ScanCancelledError("Scan cancelled by request.")

    def _on_provider_run(run_key: str, info: dict[str, Any]) -> None:
        db.record_provider_run(scan_id, run_key, info)

    def _current_cost() -> float:
        cost = estimate_scan_cost_usd(stats, mode=scan["mode"])
        stats["estimated_cost_usd"] = cost
        return cost

    try:
        _check_cancel()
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
            mock=is_mock,
            allow_fallback=is_mock,
            progress_cb=on_stage1_progress,
        )
        _check_cancel()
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
            cost_estimate_usd=_current_cost(),
            step_detail=(
                f"Generated {len(plan.search_queries)} pain queries"
                + (f" & resolved {len(resolved_accounts)} company name(s)" if resolved_accounts else "")
            ),
        )
        target_accounts = resolved_accounts

        # ------------------------------------------------------------------
        # Stage 2: Parallel Multi-Source Signal Collection (Fault-Isolated)
        # ------------------------------------------------------------------
        _check_cancel()
        accounts_store.mark_account_coverage_running(scan_id, enabled_sources)
        db.update_scan_progress(
            scan_id,
            current_step="searching_posts",
            step_detail=f"Collecting signals from {len(enabled_sources)} source(s): {', '.join(enabled_sources)}...",
        )

        def on_collect_progress(msg: str) -> None:
            db.update_scan_progress(scan_id, step_detail=msg)

        raw_items, source_results, telemetry_totals = await _collect_sources(
            sources_to_run=enabled_sources,
            plan=plan,
            target_accounts=target_accounts,
            github_orgs=github_orgs,
            max_posts_per_query=max_posts_per_query,
            max_comments_per_post=max_comments_per_post,
            max_age_days=max_age_days,
            include_comments=include_comments,
            is_mock=is_mock,
            progress_cb=on_collect_progress,
            existing_provider_runs=existing_provider_runs,
            on_provider_run=_on_provider_run,
            cancel_check=lambda: db.is_scan_cancel_requested(scan_id),
        )
        _check_cancel()

        for k, v in telemetry_totals.items():
            stats[k] = stats.get(k, 0) + v
        _sync_stats_from_source_results(stats, source_results)
        stats["activities_scraped"] = len(raw_items)

        # If ALL enabled sources raised hard errors, mark failed immediately
        if enabled_sources and all(
            (source_results.get(s) or {}).get("status") == "failed" for s in enabled_sources
        ):
            final_status, detail, err_msg = _compute_final_scan_outcome(
                enabled_sources, source_results, high_intent_count=0, total_scored=0
            )
            accounts_store.sync_scan_outcomes_to_book_of_business(
                scan_id,
                source_results=source_results,
                pitch_fingerprint=pitch_fp,
                scoring_version=scoring_version,
                product_profile_id=(scan.get("request_payload") or {}).get("product_profile_id"),
            )
            db.update_scan_progress(
                scan_id,
                status=final_status,
                step_detail=detail,
                stats=stats,
                cost_estimate_usd=_current_cost(),
                error_message=err_msg,
            )
            return db.get_scan(scan_id) or {}

        summary_parts = [f"{k}:{v['status']}({v['items_collected']})" for k, v in source_results.items()]
        db.update_scan_progress(
            scan_id,
            stats=stats,
            cost_estimate_usd=_current_cost(),
            step_detail=f"Collected {len(raw_items)} raw item(s) ({', '.join(summary_parts)})",
        )

        # ------------------------------------------------------------------
        # Stage 3: Deterministic Precision Gate (Company, Persona, Fluff, Vendor)
        # ------------------------------------------------------------------
        _check_cancel()
        db.update_scan_progress(
            scan_id,
            current_step="filtering_noise",
            step_detail="Filtering off-target companies, sales personas, fluff & vendor pitches...",
        )
        if is_mock:
            existing_urns: set[str] = set()
        else:
            existing_urns = db.get_assessed_activity_urns(
                [a.urn for a in raw_items],
                pitch_fingerprint=pitch_fp,
                scoring_version=scoring_version,
                scan_id=scan_id,
            )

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

        _check_cancel()
        scored_signals, gemini_score_calls = await classify_activities(
            filter_res.passed_for_scoring,
            account_name=account_name,
            pitch_or_pain=pitch_or_pain,
            pain_indicators=plan.pain_indicators,
            ideal_personas=plan.ideal_personas,
            target_accounts=target_accounts,
            territory_or_focus=territory_or_focus,
            mock=is_mock,
            allow_mock_fallback=is_mock,
            progress_cb=on_score_progress,
        )
        _check_cancel()
        scored_by_urn = {s["activity_urn"]: s for s in scored_signals}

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
        db.insert_signals(
            scan_id,
            scored_signals,
            pitch_fingerprint=pitch_fp,
            scoring_version=scoring_version,
        )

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
            cost_estimate_usd=_current_cost(),
            step_detail=(
                f"Scored {len(scored_signals)} item(s) — {len(high_intent_signals)} high-intent signal(s) "
                f"across {len(saved_contacts)} person contact(s)"
            ),
        )

        # ------------------------------------------------------------------
        # Stage 5: Optional Winner Profile Enrichment (LinkedIn winners only)
        # ------------------------------------------------------------------
        _check_cancel()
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

        final_status, final_detail, final_error = _compute_final_scan_outcome(
            enabled_sources,
            source_results,
            high_intent_count=len(high_intent_signals),
            total_scored=len(scored_signals),
        )
        accounts_store.sync_scan_outcomes_to_book_of_business(
            scan_id,
            source_results=source_results,
            pitch_fingerprint=pitch_fp,
            scoring_version=scoring_version,
            product_profile_id=(scan.get("request_payload") or {}).get("product_profile_id"),
        )
        db.update_scan_progress(
            scan_id,
            status=final_status,
            current_step="completed" if final_status in ("completed", "partial") else "failed",
            step_detail=final_detail,
            stats=stats,
            cost_estimate_usd=_current_cost(),
            error_message=final_error,
            clear_error_message=not bool(final_error),
        )
        return db.get_scan(scan_id) or {}

    except ScanCancelledError as exc:
        logger.info("Scan %s cancelled: %s", scan_id, exc)
        db.update_scan_progress(
            scan_id,
            status="cancelled",
            step_detail="Scan cancelled safely",
            stats=stats,
            cost_estimate_usd=_current_cost(),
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
            cost_estimate_usd=_current_cost(),
            error_message=err_msg,
        )
        return db.get_scan(scan_id) or {}


async def retry_scan_sources(
    scan_id: int,
    *,
    sources: Optional[list[str]] = None,
    github_orgs: Optional[dict[str, str]] = None,
    max_posts_per_query: Optional[int] = None,
    max_comments_per_post: int = DEFAULT_MAX_COMMENTS_PER_POST,
    max_age_days: Optional[int] = None,
    include_comments: Optional[bool] = None,
) -> dict[str, Any]:
    """
    Targeted retry / interrupted-scan recovery for failed, skipped, or incomplete
    sources on an existing scan. Inherits persisted request options, resumes existing
    provider runs without creating duplicate paid jobs, merges newly collected items
    without duplicating signals, and recomputes overall scan status.
    """
    scan = db.get_scan(scan_id)
    if not scan:
        raise ValueError(f"Scan {scan_id} not found.")

    saved_req: dict[str, Any] = dict(scan.get("request_payload") or {})
    eff_max_posts = (
        int(max_posts_per_query)
        if max_posts_per_query is not None
        else int(saved_req.get("max_posts_per_query") or DEFAULT_MAX_POSTS_PER_QUERY)
    )
    eff_max_age = (
        int(max_age_days)
        if max_age_days is not None
        else int(saved_req.get("max_age_days") or DEFAULT_MAX_AGE_DAYS)
    )
    eff_include_comments = (
        bool(include_comments)
        if include_comments is not None
        else bool(saved_req.get("include_comments", True))
    )
    eff_github_orgs = (
        github_orgs
        if github_orgs is not None
        else dict(saved_req.get("github_orgs") or {})
    )

    account_name: str = scan["account_name"]
    target_accounts: list[str] = list(scan.get("target_accounts") or [])
    territory_or_focus: str | None = scan.get("territory_or_focus")
    enabled_sources: list[str] = list(scan.get("enabled_sources") or DEFAULT_SOURCES)
    pitch_or_pain: str = scan["pitch_or_pain"]
    is_mock: bool = scan["mode"] == "mock"
    scoring_version: str = str(scan.get("scoring_version") or SCORING_VERSION)
    pitch_fp: str = db.compute_pitch_fingerprint(pitch_or_pain)
    stats: dict[str, Any] = dict(scan.get("stats") or {})
    stats["retry_attempts"] = int(scan.get("retry_count") or stats.get("retry_attempts") or 0)
    source_results: dict[str, dict[str, Any]] = dict(stats.get("source_results") or {})
    existing_provider_runs: dict[str, Any] = dict(scan.get("provider_runs") or {})

    if sources:
        sources_to_retry = [s for s in sources if s in enabled_sources] or list(sources)
    else:
        # Select sources that failed, were skipped, or never finished (e.g. interrupted scans)
        sources_to_retry = [
            s
            for s in enabled_sources
            if (source_results.get(s) or {}).get("status") not in ("succeeded", "empty")
        ]
        if not sources_to_retry:
            sources_to_retry = list(enabled_sources)

    def _check_cancel() -> None:
        if db.is_scan_cancel_requested(scan_id):
            raise ScanCancelledError("Scan retry cancelled by request.")

    def _on_provider_run(run_key: str, info: dict[str, Any]) -> None:
        db.record_provider_run(scan_id, run_key, info)

    def _current_cost() -> float:
        cost = estimate_scan_cost_usd(stats, mode=scan["mode"])
        stats["estimated_cost_usd"] = cost
        return cost

    try:
        _check_cancel()
        db.update_scan_progress(
            scan_id,
            status="running",
            current_step="searching_posts",
            step_detail=f"Retrying {len(sources_to_retry)} source(s): {', '.join(sources_to_retry)}...",
            clear_error_message=True,
        )

        # Reuse persisted Stage 1 plan if available; regenerate only if missing
        if scan.get("search_queries"):
            plan = PainQueryPlan(
                search_queries=list(scan["search_queries"]),
                account_signal_keywords=["AI", "modernization", "ERP", "data platform", "integration"],
                pain_indicators=list(scan.get("pain_indicators") or [pitch_or_pain[:120]]),
                ideal_personas=list(scan.get("target_titles") or []),
                resolved_companies=target_accounts,
            )
        else:
            plan, plan_calls = await generate_pain_query_plan(
                pitch_or_pain,
                target_accounts=target_accounts,
                territory_or_focus=territory_or_focus,
                mock=is_mock,
                allow_fallback=is_mock,
            )
            stats["gemini_requests"] = stats.get("gemini_requests", 0) + plan_calls
            target_accounts = plan.resolved_companies or target_accounts
            db.update_scan_progress(
                scan_id,
                search_queries=plan.search_queries,
                target_titles=plan.ideal_personas,
                pain_indicators=plan.pain_indicators,
                target_accounts=target_accounts,
                cost_estimate_usd=_current_cost(),
            )

        _check_cancel()

        def on_progress(msg: str) -> None:
            db.update_scan_progress(scan_id, step_detail=msg)

        raw_items, retry_results, telemetry_totals = await _collect_sources(
            sources_to_run=sources_to_retry,
            plan=plan,
            target_accounts=target_accounts,
            github_orgs=eff_github_orgs,
            max_posts_per_query=eff_max_posts,
            max_comments_per_post=max_comments_per_post,
            max_age_days=eff_max_age,
            include_comments=eff_include_comments,
            is_mock=is_mock,
            progress_cb=on_progress,
            existing_provider_runs=existing_provider_runs,
            on_provider_run=_on_provider_run,
            cancel_check=lambda: db.is_scan_cancel_requested(scan_id),
        )
        _check_cancel()

        # Merge updated source outcomes & telemetry into existing scan stats
        for src_name, outcome in retry_results.items():
            source_results[src_name] = outcome
            if src_name not in enabled_sources:
                enabled_sources.append(src_name)
        for k, v in telemetry_totals.items():
            stats[k] = stats.get(k, 0) + v
        _sync_stats_from_source_results(stats, source_results)
        stats["activities_scraped"] = sum(
            int(v.get("items_collected", 0)) for v in source_results.values()
        )

        # Deduplicate against URNs already assessed for this scan / (pitch, scoring_version)
        existing_scan_signals = db.list_signals(scan_id=scan_id, limit=5000)
        existing_urns = {s["activity_urn"] for s in existing_scan_signals}
        if not is_mock:
            existing_urns |= db.get_assessed_activity_urns(
                [a.urn for a in raw_items],
                pitch_fingerprint=pitch_fp,
                scoring_version=scoring_version,
                scan_id=scan_id,
            )

        filter_res = filter_activities(
            raw_items,
            existing_urns=existing_urns,
            max_age_days=eff_max_age,
            exclude_vendor_terms=plan.exclude_vendor_terms,
            target_accounts=target_accounts,
            excluded_persona_keywords=plan.excluded_persona_keywords,
            ideal_personas=plan.ideal_personas,
        )
        stats["duplicates_dropped"] = stats.get("duplicates_dropped", 0) + filter_res.duplicates_dropped
        stats["stale_dropped"] = stats.get("stale_dropped", 0) + filter_res.stale_dropped
        stats["noise_dropped"] = stats.get("noise_dropped", 0) + filter_res.noise_dropped
        stats["vendors_dropped"] = stats.get("vendors_dropped", 0) + filter_res.vendors_dropped
        stats["off_target_dropped"] = stats.get("off_target_dropped", 0) + filter_res.off_target_dropped
        stats["persona_dropped"] = stats.get("persona_dropped", 0) + filter_res.persona_dropped
        stats["activities_passed_filter"] = (
            stats.get("activities_passed_filter", 0) + len(filter_res.passed_for_scoring)
        )

        if filter_res.passed_for_scoring:
            _check_cancel()
            db.update_scan_progress(
                scan_id,
                current_step="scoring_signals",
                step_detail=f"Scoring {len(filter_res.passed_for_scoring)} newly retried item(s)...",
                stats=stats,
                cost_estimate_usd=_current_cost(),
            )
            scored_signals, gemini_calls = await classify_activities(
                filter_res.passed_for_scoring,
                account_name=account_name,
                pitch_or_pain=pitch_or_pain,
                pain_indicators=plan.pain_indicators,
                ideal_personas=plan.ideal_personas,
                target_accounts=target_accounts,
                territory_or_focus=territory_or_focus,
                mock=is_mock,
                allow_mock_fallback=is_mock,
                progress_cb=on_progress,
            )
            _check_cancel()
            stats["gemini_requests"] = stats.get("gemini_requests", 0) + gemini_calls
            scored_by_urn = {s["activity_urn"]: s for s in scored_signals}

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
            db.insert_signals(
                scan_id,
                scored_signals,
                pitch_fingerprint=pitch_fp,
                scoring_version=scoring_version,
            )

        total_scored, high_intent_total, total_contacts = db.count_scan_signals(
            scan_id, high_intent_threshold=ENRICH_CONFIDENCE_THRESHOLD
        )
        stats["signals_scored"] = total_scored
        stats["high_intent_signals"] = high_intent_total
        stats["profiles_discovered"] = total_contacts

        final_status, final_detail, final_error = _compute_final_scan_outcome(
            enabled_sources,
            source_results,
            high_intent_count=high_intent_total,
            total_scored=total_scored,
        )
        accounts_store.sync_scan_outcomes_to_book_of_business(
            scan_id,
            source_results=source_results,
            pitch_fingerprint=pitch_fp,
            scoring_version=scoring_version,
            product_profile_id=saved_req.get("product_profile_id"),
        )
        db.update_scan_progress(
            scan_id,
            status=final_status,
            current_step="completed" if final_status in ("completed", "partial") else "failed",
            step_detail=final_detail,
            stats=stats,
            cost_estimate_usd=_current_cost(),
            error_message=final_error,
            clear_error_message=not bool(final_error),
        )
        return db.get_scan(scan_id) or {}

    except ScanCancelledError as exc:
        logger.info("Retry for scan %s cancelled: %s", scan_id, exc)
        db.update_scan_progress(
            scan_id,
            status="cancelled",
            step_detail="Retry cancelled safely",
            stats=stats,
            cost_estimate_usd=_current_cost(),
        )
        return db.get_scan(scan_id) or {}

    except Exception as exc:
        err_msg = str(exc).strip() or f"{type(exc).__name__}"
        logger.exception("Retry for scan %s failed: %s", scan_id, err_msg)
        db.update_scan_progress(
            scan_id,
            status="failed",
            step_detail="Targeted retry stopped due to error",
            stats=stats,
            cost_estimate_usd=_current_cost(),
            error_message=err_msg,
        )
        return db.get_scan(scan_id) or {}
