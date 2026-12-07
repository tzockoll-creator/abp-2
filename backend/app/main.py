"""FastAPI application and agent-ready REST routes for signal-watch."""

from __future__ import annotations

import asyncio
import csv
import io
import sqlite3
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Iterator, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from app import accounts as accounts_store
from app import buying_committee as buying_committee_service
from app import db
from app import priorities as priority_engine
from app.config import get_settings
from app.pipeline.runner import retry_scan_sources, run_scan_pipeline
from app.schemas import (
    AccountCreateRequest,
    AccountListResponse,
    AccountPatchRequest,
    AccountResponse,
    BatchBuyingCommitteeDiscoverRequest,
    BuyingCommitteeDiscoverRequest,
    CsvImportCommitRequest,
    CsvImportPreviewRequest,
    HealthResponse,
    ManualStakeholderCreateRequest,
    ProductProfileCreateRequest,
    ProductProfilePatchRequest,
    ProductProfileResponse,
    ScanCreateRequest,
    ScanDetailResponse,
    ScanRetryRequest,
    ScanSummaryResponse,
    SignalPageResponse,
    SignalPatchRequest,
    SignalResponse,
    SignalScope,
    SignalSource,
    SignalStatus,
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    db.init_db()
    db.mark_interrupted_scans_on_startup()
    yield


app = FastAPI(
    title="signal-watch API",
    version="2.2.0",
    description=(
        "Local Multi-Source Pain-First B2B buying-signal engine and agent-ready API. "
        "Collects account & person signals across LinkedIn, ATS Job Postings, Executive News & "
        "Engineering Blogs, SEC EDGAR / Earnings Calls, Conference Talks & YouTube, and GitHub, "
        "with per-source partial-completion tracking, targeted retries, server-side pagination, "
        "and unbounded streaming CSV export."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get(
    "/api/health",
    response_model=HealthResponse,
    operation_id="get_health_and_budget",
    summary="Check API key readiness, per-source availability, and remaining daily live-scan budget",
)
def get_health() -> HealthResponse:
    settings = get_settings()
    used_today = db.count_live_scans_today()
    remaining = max(0, settings.max_daily_live_scans - used_today)
    spend_today = db.sum_live_spend_today_usd()
    remaining_spend = round(max(0.0, settings.max_daily_spend_usd - spend_today), 4)
    return HealthResponse(
        status="ok",
        has_gemini_key=settings.has_gemini_key,
        has_apify_token=settings.has_apify_token,
        has_serper_key=settings.has_serper_key,
        has_sec_user_agent=settings.has_sec_user_agent,
        has_github_token=settings.has_github_token,
        available_sources=settings.source_readiness(),
        live_ready=len(settings.missing_live_keys(["linkedin"])) == 0,
        live_scans_today=used_today,
        max_daily_live_scans=settings.max_daily_live_scans,
        remaining_live_scans_today=remaining,
        interrupted_scans_count=db.count_interrupted_scans(),
        daily_estimated_spend_usd=spend_today,
        max_daily_spend_usd=settings.max_daily_spend_usd,
        remaining_daily_spend_usd=remaining_spend,
    )


@app.post(
    "/api/scans",
    response_model=ScanDetailResponse,
    status_code=202,
    operation_id="create_scan",
    summary="Trigger a multi-source Pain-First buying-signal scan (async background or ?wait=true)",
)
async def create_scan_endpoint(
    payload: ScanCreateRequest,
    background_tasks: BackgroundTasks,
    response: Response,
    wait: bool = Query(
        default=False,
        description=(
            "When true, executes synchronously and returns 200 OK with completed scan "
            "and top_signals in a single call (recommended for autonomous agents)."
        ),
    ),
) -> ScanDetailResponse:
    settings = get_settings()
    mode = "mock" if payload.mock else "live"

    # Merge durable Book of Business accounts if `account_ids` were provided
    linked_account_ids: list[int] = []
    merged_targets = list(payload.resolved_target_accounts())
    merged_github_orgs = dict(payload.github_orgs or {})
    merged_domain = payload.account_domain
    if payload.account_ids:
        seen_names = {n.lower() for n in merged_targets}
        for aid in dict.fromkeys(payload.account_ids):
            acct = accounts_store.get_account(int(aid))
            if not acct:
                continue
            linked_account_ids.append(int(acct["id"]))
            cname = str(acct["canonical_name"]).strip()
            if cname and cname.lower() not in seen_names:
                seen_names.add(cname.lower())
                merged_targets.append(cname)
            gh_slug = (acct.get("source_identifiers") or {}).get("github_org")
            if gh_slug and cname not in merged_github_orgs:
                merged_github_orgs[cname] = str(gh_slug)
            if len(payload.account_ids) == 1 and not merged_domain and acct.get("domain"):
                merged_domain = str(acct["domain"])

    effective_payload = payload.model_copy(
        update={
            "target_accounts": merged_targets[:50],
            "github_orgs": merged_github_orgs,
            "account_domain": merged_domain,
        }
    )
    target_accounts = effective_payload.resolved_target_accounts()
    display_account = effective_payload.resolved_display_account_name()
    selected_sources = list(effective_payload.sources)
    request_payload = effective_payload.normalized_request_payload(
        scoring_version=settings.scoring_version
    )
    request_payload["account_ids"] = linked_account_ids
    request_payload["product_profile_id"] = payload.product_profile_id
    request_fingerprint = effective_payload.compute_fingerprint(
        scoring_version=settings.scoring_version
    )

    if payload.reuse_within_hours is not None:
        existing = db.find_recent_matching_scan(
            account_name=display_account,
            pitch_or_pain=payload.pitch_or_pain,
            mode=mode,
            within_hours=payload.reuse_within_hours,
            target_accounts=target_accounts,
            territory_or_focus=payload.territory_or_focus,
            enabled_sources=selected_sources,
            request_fingerprint=request_fingerprint,
        )
        if existing:
            if wait and existing["status"] in ("queued", "running"):
                for _ in range(60):
                    await asyncio.sleep(1.0)
                    refreshed = db.get_scan(existing["id"])
                    if refreshed and refreshed["status"] in (
                        "completed",
                        "partial",
                        "failed",
                        "cancelled",
                        "interrupted",
                    ):
                        refreshed["reused_existing"] = True
                        response.status_code = 200
                        return ScanDetailResponse(**refreshed)
            response.status_code = 200
            return ScanDetailResponse(**existing)

    if not payload.mock:
        missing = settings.missing_live_keys(selected_sources)
        if missing:
            raise HTTPException(
                status_code=400,
                detail={
                    "error_code": "MISSING_LIVE_KEYS",
                    "message": f"Missing required environment variable(s) for Live Mode: {', '.join(missing)}",
                    "missing_keys": missing,
                },
            )
        used_today = db.count_live_scans_today()
        if used_today >= settings.max_daily_live_scans:
            raise HTTPException(
                status_code=429,
                detail={
                    "error_code": "DAILY_BUDGET_EXCEEDED",
                    "message": (
                        f"Daily live-scan cap reached ({used_today}/{settings.max_daily_live_scans}). "
                        "Increase MAX_DAILY_LIVE_SCANS in .env or use mock=true."
                    ),
                },
            )
        spend_today = db.sum_live_spend_today_usd()
        if settings.max_daily_spend_usd > 0 and spend_today >= settings.max_daily_spend_usd:
            raise HTTPException(
                status_code=429,
                detail={
                    "error_code": "DAILY_SPEND_LIMIT_EXCEEDED",
                    "message": (
                        f"Daily estimated spend limit reached (${spend_today:.2f}/${settings.max_daily_spend_usd:.2f}). "
                        "Increase MAX_DAILY_ESTIMATED_SPEND_USD in .env or use mock=true."
                    ),
                },
            )

    scan_id = db.create_scan(
        account_name=display_account,
        account_domain=effective_payload.account_domain,
        pitch_or_pain=payload.pitch_or_pain,
        mode=mode,
        target_accounts=target_accounts,
        territory_or_focus=payload.territory_or_focus,
        enabled_sources=selected_sources,
        enrich_winners=payload.enrich_winners,
        request_payload=request_payload,
        request_fingerprint=request_fingerprint,
        scoring_version=settings.scoring_version,
        max_retries=settings.max_retries_per_scan,
    )
    if linked_account_ids:
        accounts_store.link_scan_accounts(scan_id, linked_account_ids)

    if wait:
        completed_scan = await run_scan_pipeline(
            scan_id,
            sources=selected_sources,
            github_orgs=merged_github_orgs,
            max_posts_per_query=payload.max_posts_per_query,
            max_age_days=payload.max_age_days,
            include_comments=payload.include_comments,
            enrich_winners=payload.enrich_winners,
        )
        response.status_code = 200
        return ScanDetailResponse(**completed_scan)

    background_tasks.add_task(
        run_scan_pipeline,
        scan_id,
        sources=selected_sources,
        github_orgs=merged_github_orgs,
        max_posts_per_query=payload.max_posts_per_query,
        max_age_days=payload.max_age_days,
        include_comments=payload.include_comments,
        enrich_winners=payload.enrich_winners,
    )
    created = db.get_scan(scan_id)
    if not created:
        raise HTTPException(status_code=500, detail="Failed to initialize scan.")
    return ScanDetailResponse(**created)


@app.post(
    "/api/scans/{scan_id}/retry",
    response_model=ScanDetailResponse,
    status_code=202,
    operation_id="retry_scan_sources",
    summary="Retry failed, skipped, or explicitly targeted sources on an existing scan",
)
async def retry_scan_endpoint(
    scan_id: int,
    background_tasks: BackgroundTasks,
    response: Response,
    payload: Optional[ScanRetryRequest] = None,
    wait: bool = Query(default=False, description="When true, executes retry synchronously."),
) -> ScanDetailResponse:
    scan = db.get_scan(scan_id)
    if not scan:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "SCAN_NOT_FOUND", "message": f"Scan {scan_id} not found."},
        )

    retry_count = int(scan.get("retry_count") or 0)
    max_retries = int(scan.get("max_retries") or get_settings().max_retries_per_scan)
    if retry_count >= max_retries:
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "MAX_RETRIES_EXCEEDED",
                "message": (
                    f"Scan #{scan_id} reached its bounded retry limit ({retry_count}/{max_retries}). "
                    "Launch a fresh scan if you want to re-run from scratch."
                ),
            },
        )

    req = payload or ScanRetryRequest()
    target_sources = list(req.sources) if req.sources else None

    if scan["mode"] == "live":
        settings = get_settings()
        check_sources = target_sources or list(scan.get("enabled_sources") or ["linkedin"])
        missing = settings.missing_live_keys(check_sources)
        if missing:
            raise HTTPException(
                status_code=400,
                detail={
                    "error_code": "MISSING_LIVE_KEYS",
                    "message": f"Missing required environment variable(s) for Live Mode: {', '.join(missing)}",
                    "missing_keys": missing,
                },
            )
        spend_today = db.sum_live_spend_today_usd()
        if settings.max_daily_spend_usd > 0 and spend_today >= settings.max_daily_spend_usd:
            raise HTTPException(
                status_code=429,
                detail={
                    "error_code": "DAILY_SPEND_LIMIT_EXCEEDED",
                    "message": (
                        f"Daily estimated spend limit reached (${spend_today:.2f}/${settings.max_daily_spend_usd:.2f})."
                    ),
                },
            )

    db.increment_scan_retry(scan_id)

    if wait:
        updated = await retry_scan_sources(
            scan_id,
            sources=target_sources,
            github_orgs=req.github_orgs,
            max_posts_per_query=req.max_posts_per_query,
            max_age_days=req.max_age_days,
            include_comments=req.include_comments,
        )
        response.status_code = 200
        return ScanDetailResponse(**updated)

    db.update_scan_progress(
        scan_id,
        status="running",
        current_step="searching_posts",
        step_detail="Queued targeted source retry...",
    )
    background_tasks.add_task(
        retry_scan_sources,
        scan_id,
        sources=target_sources,
        github_orgs=req.github_orgs,
        max_posts_per_query=req.max_posts_per_query,
        max_age_days=req.max_age_days,
        include_comments=req.include_comments,
    )
    refreshed = db.get_scan(scan_id)
    assert refreshed is not None
    return ScanDetailResponse(**refreshed)


@app.post(
    "/api/scans/{scan_id}/cancel",
    response_model=ScanDetailResponse,
    operation_id="cancel_scan",
    summary="Request safe cancellation of a queued or running scan",
)
def cancel_scan_endpoint(scan_id: int) -> ScanDetailResponse:
    cancelled = db.request_scan_cancel(scan_id)
    if not cancelled:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "SCAN_NOT_FOUND", "message": f"Scan {scan_id} not found."},
        )
    return ScanDetailResponse(**cancelled)


@app.get(
    "/api/scans",
    response_model=list[ScanSummaryResponse],
    operation_id="list_scans",
    summary="List recent scans with live status and summary stats",
)
def list_scans_endpoint(
    limit: int = Query(default=25, ge=1, le=100),
) -> list[ScanSummaryResponse]:
    rows = db.list_scans(limit=limit)
    return [ScanSummaryResponse(**r) for r in rows]


@app.get(
    "/api/scans/{scan_id}",
    response_model=ScanDetailResponse,
    operation_id="get_scan",
    summary="Get full details, per-source results/warnings, backed-in contacts, and live progress",
)
def get_scan_endpoint(scan_id: int) -> ScanDetailResponse:
    scan = db.get_scan(scan_id)
    if not scan:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "SCAN_NOT_FOUND", "message": f"Scan {scan_id} not found."},
        )
    return ScanDetailResponse(**scan)


@app.get(
    "/api/signals",
    response_model=list[SignalResponse],
    operation_id="list_signals",
    summary="Query surfaced buying signals filtered server-side by scan, account, source, scope, confidence, and status",
)
def list_signals_endpoint(
    scan_id: Optional[int] = Query(default=None, description="Filter by scan ID"),
    account_name: Optional[str] = Query(default=None, description="Substring match on scan account or author company"),
    account_domain: Optional[str] = Query(default=None, description="Exact match on account domain"),
    source: Optional[SignalSource] = Query(default=None, description="Filter by collector source"),
    scope: Optional[SignalScope] = Query(default=None, description="Filter by 'person' or 'account' scope"),
    min_confidence: float = Query(default=0.0, ge=0.0, le=1.0, description="Minimum confidence score (0.0-1.0)"),
    status: Optional[SignalStatus] = Query(default=None, description="Filter by signal workflow status"),
    relevant_only: bool = Query(default=False, description="Only return signals marked is_relevant=true"),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[SignalResponse]:
    rows = db.list_signals(
        scan_id=scan_id,
        account_name=account_name,
        account_domain=account_domain,
        source=source,
        scope=scope,
        min_confidence=min_confidence,
        status=status,
        relevant_only=relevant_only,
        limit=limit,
        offset=offset,
    )
    return [SignalResponse(**r) for r in rows]


@app.get(
    "/api/signals/page",
    response_model=SignalPageResponse,
    operation_id="list_signals_paginated",
    summary="Server-side filtered and deterministically paginated signals with accurate SQL status & source counts",
)
def list_signals_page_endpoint(
    scan_id: Optional[int] = Query(default=None),
    account_name: Optional[str] = Query(default=None),
    account_domain: Optional[str] = Query(default=None),
    source: Optional[SignalSource] = Query(default=None),
    scope: Optional[SignalScope] = Query(default=None),
    min_confidence: float = Query(default=0.0, ge=0.0, le=1.0),
    status: Optional[SignalStatus] = Query(default=None),
    relevant_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> SignalPageResponse:
    page = db.query_signals_page(
        scan_id=scan_id,
        account_name=account_name,
        account_domain=account_domain,
        source=source,
        scope=scope,
        min_confidence=min_confidence,
        status=status,
        relevant_only=relevant_only,
        limit=limit,
        offset=offset,
    )
    return SignalPageResponse(
        items=[SignalResponse(**r) for r in page["items"]],
        total=page["total"],
        limit=page["limit"],
        offset=page["offset"],
        has_more=page["has_more"],
        status_counts=page["status_counts"],
        source_counts=page["source_counts"],
    )


CSV_HEADERS = [
    "signal_id",
    "scan_id",
    "source",
    "scope",
    "account_name",
    "account_domain",
    "contact_name",
    "contact_title",
    "contact_company",
    "contact_location",
    "author_role_fit",
    "persona_rationale",
    "contact_linkedin_url",
    "item_title",
    "activity_type",
    "published_at",
    "confidence",
    "signal_type",
    "status",
    "dismiss_reason",
    "quote_verified",
    "evidence_quote",
    "linkedin_note",
    "suggested_angle",
    "post_url",
    "reasoning",
    "agent_notes",
]


@app.get(
    "/api/signals/export.csv",
    operation_id="export_signals_csv",
    summary="Stream every matching buying signal as CSV without truncation",
)
def export_signals_csv_endpoint(
    scan_id: Optional[int] = Query(default=None),
    account_name: Optional[str] = Query(default=None),
    account_domain: Optional[str] = Query(default=None),
    source: Optional[SignalSource] = Query(default=None),
    scope: Optional[SignalScope] = Query(default=None),
    min_confidence: float = Query(default=0.0, ge=0.0, le=1.0),
    status: Optional[SignalStatus] = Query(default=None),
    relevant_only: bool = Query(default=False),
) -> StreamingResponse:
    def _stream_csv() -> Iterator[str]:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(CSV_HEADERS)
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate(0)

        for batch in db.iter_signals_batched(
            scan_id=scan_id,
            account_name=account_name,
            account_domain=account_domain,
            source=source,
            scope=scope,
            min_confidence=min_confidence,
            status=status,
            relevant_only=relevant_only,
            batch_size=500,
        ):
            for r in batch:
                writer.writerow(
                    [
                        r["id"],
                        r["scan_id"],
                        r["source"],
                        r["scope"],
                        r["account_name"],
                        r["account_domain"] or "",
                        r["contact_name"],
                        r["contact_title"],
                        r["contact_company"] or "",
                        r["contact_location"] or "",
                        r["author_role_fit"],
                        r["persona_rationale"],
                        r["contact_linkedin_url"],
                        r["item_title"] or "",
                        r["activity_type"],
                        r["published_at"] or "",
                        r["confidence"],
                        r["signal_type"],
                        r["status"],
                        r["dismiss_reason"] or "",
                        r["quote_verified"],
                        r["evidence_quote"],
                        r["linkedin_note"],
                        r["suggested_angle"],
                        r["post_url"],
                        r["reasoning"],
                        r["agent_notes"] or "",
                    ]
                )
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate(0)

    filename = f"signal-watch-scan-{scan_id}.csv" if scan_id else "signal-watch-signals.csv"
    return StreamingResponse(
        _stream_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.patch(
    "/api/signals/{signal_id}",
    response_model=SignalResponse,
    operation_id="update_signal",
    summary="Update signal workflow status, dismiss_reason, or agent notes",
)
def update_signal_endpoint(signal_id: int, payload: SignalPatchRequest) -> SignalResponse:
    existing = db.get_signal(signal_id)
    if not existing:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "SIGNAL_NOT_FOUND", "message": f"Signal {signal_id} not found."},
        )

    update_notes = "agent_notes" in payload.model_fields_set
    update_dismiss = "dismiss_reason" in payload.model_fields_set
    updated = db.update_signal(
        signal_id,
        status=payload.status,
        agent_notes=payload.agent_notes,
        update_notes=update_notes,
        dismiss_reason=payload.dismiss_reason,
        update_dismiss_reason=update_dismiss,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Signal not found.")
    return SignalResponse(**updated)


# ---------------------------------------------------------------------------
# Phase 2: Persistent Book of Business (Accounts, CSV Import, Profiles)
# ---------------------------------------------------------------------------


@app.get(
    "/api/accounts",
    response_model=AccountListResponse,
    operation_id="list_accounts",
    summary="List durable Book of Business accounts with research coverage, freshness, and signal counts",
)
def list_accounts_endpoint(
    search: Optional[str] = Query(default=None, description="Search canonical name, original name, domain, or CRM ID"),
    territory: Optional[str] = Query(default=None),
    owner: Optional[str] = Query(default=None),
    match_status: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> AccountListResponse:
    page = accounts_store.list_accounts(
        search=search,
        territory=territory,
        owner=owner,
        match_status=match_status,
        limit=limit,
        offset=offset,
    )
    return AccountListResponse(
        items=[AccountResponse(**item) for item in page["items"]],
        total=page["total"],
        limit=page["limit"],
        offset=page["offset"],
        has_more=page["has_more"],
    )


@app.post(
    "/api/accounts",
    response_model=AccountResponse,
    status_code=201,
    operation_id="create_account",
    summary="Create a durable Book of Business account record independent of scans",
)
def create_account_endpoint(payload: AccountCreateRequest) -> AccountResponse:
    try:
        created = accounts_store.create_account(payload.model_dump())
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "DUPLICATE_ACCOUNT_IDENTIFIER",
                "message": f"An account with that CRM ID or domain already exists ({exc}).",
            },
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return AccountResponse(**created)


@app.post(
    "/api/accounts/import/preview",
    operation_id="preview_accounts_csv_import",
    summary="Validate a CSV book of business with column mapping, row-level errors, and ambiguity candidates",
)
def preview_accounts_import_endpoint(payload: CsvImportPreviewRequest) -> dict[str, Any]:
    return accounts_store.preview_csv_import(
        payload.csv_text,
        column_mapping=payload.column_mapping,
    )


@app.post(
    "/api/accounts/import/commit",
    operation_id="commit_accounts_csv_import",
    summary="Idempotently import/update accounts from CSV with explicit ambiguity resolutions",
)
def commit_accounts_import_endpoint(payload: CsvImportCommitRequest) -> dict[str, Any]:
    resolutions_dict = {
        k: v.model_dump() for k, v in (payload.resolutions or {}).items()
    }
    return accounts_store.commit_csv_import(
        payload.csv_text,
        column_mapping=payload.column_mapping,
        resolutions=resolutions_dict,
    )


@app.get(
    "/api/accounts/{account_id}",
    response_model=AccountResponse,
    operation_id="get_account",
    summary="Get a single durable Book of Business account with research coverage and freshness",
)
def get_account_endpoint(account_id: int) -> AccountResponse:
    acct = accounts_store.get_account(account_id)
    if not acct:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "ACCOUNT_NOT_FOUND", "message": f"Account {account_id} not found."},
        )
    return AccountResponse(**acct)


@app.patch(
    "/api/accounts/{account_id}",
    response_model=AccountResponse,
    operation_id="update_account",
    summary="Update durable account metadata, notes, territory, owner, technologies, or parent relationship",
)
def update_account_endpoint(account_id: int, payload: AccountPatchRequest) -> AccountResponse:
    patch_dict = payload.model_dump(exclude_unset=True)
    try:
        updated = accounts_store.update_account(account_id, patch_dict)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "DUPLICATE_ACCOUNT_IDENTIFIER",
                "message": f"CRM ID or domain conflicts with another account ({exc}).",
            },
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "ACCOUNT_NOT_FOUND", "message": f"Account {account_id} not found."},
        )
    return AccountResponse(**updated)


@app.delete(
    "/api/accounts/{account_id}",
    status_code=204,
    operation_id="delete_account",
    summary="Delete a Book of Business account record",
)
def delete_account_endpoint(account_id: int) -> Response:
    deleted = accounts_store.delete_account(account_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "ACCOUNT_NOT_FOUND", "message": f"Account {account_id} not found."},
        )
    return Response(status_code=204)


@app.get(
    "/api/accounts/{account_id}/evidence",
    operation_id="list_account_evidence",
    summary="List raw source evidence preserved for an account (separate from assessments)",
)
def list_account_evidence_endpoint(
    account_id: int,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    if not accounts_store.get_account(account_id):
        raise HTTPException(
            status_code=404,
            detail={"error_code": "ACCOUNT_NOT_FOUND", "message": f"Account {account_id} not found."},
        )
    return accounts_store.list_account_evidence(account_id, limit=limit)


@app.get(
    "/api/accounts/{account_id}/assessments",
    operation_id="list_account_assessments",
    summary="List pitch/version-scoped assessments linked to an account's evidence",
)
def list_account_assessments_endpoint(
    account_id: int,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    if not accounts_store.get_account(account_id):
        raise HTTPException(
            status_code=404,
            detail={"error_code": "ACCOUNT_NOT_FOUND", "message": f"Account {account_id} not found."},
        )
    return accounts_store.list_account_assessments(account_id, limit=limit)


@app.get(
    "/api/product-profiles",
    response_model=list[ProductProfileResponse],
    operation_id="list_product_profiles",
    summary="List reusable Product / Use-Case profiles",
)
def list_product_profiles_endpoint() -> list[ProductProfileResponse]:
    return [ProductProfileResponse(**p) for p in accounts_store.list_product_profiles()]


@app.post(
    "/api/product-profiles",
    response_model=ProductProfileResponse,
    status_code=201,
    operation_id="create_product_profile",
    summary="Create a reusable Product / Use-Case profile",
)
def create_product_profile_endpoint(payload: ProductProfileCreateRequest) -> ProductProfileResponse:
    try:
        created = accounts_store.create_product_profile(payload.model_dump())
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail={"error_code": "DUPLICATE_PROFILE_NAME", "message": f"Profile name already exists ({exc})."},
        ) from exc
    return ProductProfileResponse(**created)


@app.patch(
    "/api/product-profiles/{profile_id}",
    response_model=ProductProfileResponse,
    operation_id="update_product_profile",
    summary="Update a saved Product / Use-Case profile",
)
def update_product_profile_endpoint(
    profile_id: int,
    payload: ProductProfilePatchRequest,
) -> ProductProfileResponse:
    patch_dict = payload.model_dump(exclude_unset=True)
    try:
        updated = accounts_store.update_product_profile(profile_id, patch_dict)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail={"error_code": "DUPLICATE_PROFILE_NAME", "message": f"Profile name already exists ({exc})."},
        ) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Product profile not found.")
    return ProductProfileResponse(**updated)


@app.delete(
    "/api/product-profiles/{profile_id}",
    status_code=204,
    operation_id="delete_product_profile",
    summary="Delete a saved Product / Use-Case profile",
)
def delete_product_profile_endpoint(profile_id: int) -> Response:
    if not accounts_store.delete_product_profile(profile_id):
        raise HTTPException(status_code=404, detail="Product profile not found.")
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Phase 3: Explainable Account Priorities & Sourced Account Briefs
# ---------------------------------------------------------------------------


@app.get(
    "/api/priorities",
    operation_id="list_explainable_account_priorities",
    summary="Rank durable Book of Business accounts across Fit, Timing, Evidence, Access, and Disqualifiers",
)
def list_account_priorities_endpoint(
    product_profile_id: Optional[int] = Query(default=None),
    limit: int = Query(default=10, ge=1, le=50),
    min_priority_score: float = Query(default=35.0, ge=0.0, le=100.0),
    w_fit: Optional[float] = Query(default=None, ge=0.0, le=1.0),
    w_timing: Optional[float] = Query(default=None, ge=0.0, le=1.0),
    w_evidence: Optional[float] = Query(default=None, ge=0.0, le=1.0),
    w_access: Optional[float] = Query(default=None, ge=0.0, le=1.0),
    w_disqualifiers: Optional[float] = Query(default=None, ge=0.0, le=1.0),
    save_snapshots: bool = Query(default=False, description="Persist snapshots to track priority deltas over time."),
) -> dict[str, Any]:
    weights: dict[str, float] = {}
    if w_fit is not None:
        weights["fit"] = w_fit
    if w_timing is not None:
        weights["timing"] = w_timing
    if w_evidence is not None:
        weights["evidence"] = w_evidence
    if w_access is not None:
        weights["access"] = w_access
    if w_disqualifiers is not None:
        weights["disqualifiers"] = w_disqualifiers

    return priority_engine.rank_account_priorities(
        product_profile_id=product_profile_id,
        weights=weights or None,
        limit=limit,
        min_priority_score=min_priority_score,
        save_snapshots=save_snapshots,
    )


@app.get(
    "/api/accounts/{account_id}/brief",
    operation_id="get_sourced_account_brief",
    summary="Build a fully sourced Account Brief with traceable evidence, labeled hypotheses, and explicit unknowns",
)
def get_account_brief_endpoint(
    account_id: int,
    product_profile_id: Optional[int] = Query(default=None),
) -> dict[str, Any]:
    brief = priority_engine.build_account_brief(
        account_id,
        product_profile_id=product_profile_id,
    )
    if not brief:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "ACCOUNT_NOT_FOUND", "message": f"Account {account_id} not found."},
        )
    return brief


# ---------------------------------------------------------------------------
# Phase 4: Buying Committee Discovery & Stakeholder Coverage
# ---------------------------------------------------------------------------


@app.get(
    "/api/accounts/{account_id}/buying-committee",
    operation_id="get_account_buying_committee",
    summary="Retrieve researched buying-committee stakeholders, role coverage, and explicit missing-role gaps",
)
def get_account_buying_committee_endpoint(account_id: int) -> dict[str, Any]:
    committee = buying_committee_service.get_buying_committee(account_id)
    if not committee:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "ACCOUNT_NOT_FOUND", "message": f"Account {account_id} not found."},
        )
    return committee


@app.post(
    "/api/accounts/{account_id}/buying-committee/discover",
    operation_id="discover_account_buying_committee",
    summary="Run bounded buying-committee stakeholder discovery (mock or live public sources) for an account",
)
async def discover_account_buying_committee_endpoint(
    account_id: int,
    payload: BuyingCommitteeDiscoverRequest,
) -> dict[str, Any]:
    try:
        result = await buying_committee_service.discover_buying_committee(
            account_id,
            product_profile_id=payload.product_profile_id,
            roles=list(payload.roles),
            mock=payload.mock,
            verify_affiliation=payload.verify_affiliation,
            max_stakeholders=payload.max_stakeholders,
            max_budget_usd=payload.max_budget_usd,
            depth=payload.depth,
        )
    except ValueError as exc:
        if "DAILY_SPEND_LIMIT_EXCEEDED" in str(exc):
            raise HTTPException(
                status_code=429,
                detail={"error_code": "DAILY_SPEND_LIMIT_EXCEEDED", "message": str(exc)},
            ) from exc
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not result:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "ACCOUNT_NOT_FOUND", "message": f"Account {account_id} not found."},
        )
    return result


@app.post(
    "/api/accounts/{account_id}/stakeholders",
    status_code=201,
    operation_id="add_manual_stakeholder",
    summary="Record a known stakeholder or warm introduction route with explicit source and verification status",
)
def add_manual_stakeholder_endpoint(
    account_id: int,
    payload: ManualStakeholderCreateRequest,
) -> dict[str, Any]:
    result = buying_committee_service.add_manual_stakeholder(account_id, payload)
    if not result:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "ACCOUNT_NOT_FOUND", "message": f"Account {account_id} not found."},
        )
    return result


@app.post(
    "/api/priorities/discover-top",
    operation_id="discover_buying_committees_for_top_priorities",
    summary="Run bounded stakeholder discovery across the top N prioritized accounts within an explicit total USD cap",
)
async def discover_top_priorities_buying_committee_endpoint(
    payload: BatchBuyingCommitteeDiscoverRequest,
) -> dict[str, Any]:
    ranked = priority_engine.rank_account_priorities(
        product_profile_id=payload.product_profile_id,
        limit=payload.top_n,
    )
    targets = list(ranked["recommended"])
    if not payload.only_recommended and len(targets) < payload.top_n:
        needed = payload.top_n - len(targets)
        targets.extend(ranked["insufficient_evidence"][:needed])

    remaining_budget = payload.max_budget_usd
    results: list[dict[str, Any]] = []
    total_cost = 0.0
    total_requests = 0
    warnings: list[str] = []

    for acct_item in targets[: payload.top_n]:
        if not payload.mock and remaining_budget <= 0.0:
            warnings.append(
                f"Stopped batch discovery after {len(results)} account(s) because total max_budget_usd (${payload.max_budget_usd:.2f}) was exhausted."
            )
            break
        per_acct_budget = (
            remaining_budget
            if payload.mock
            else round(remaining_budget / max(1, len(targets) - len(results)), 4)
        )
        try:
            res = await buying_committee_service.discover_buying_committee(
                int(acct_item["account_id"]),
                product_profile_id=payload.product_profile_id,
                mock=payload.mock,
                verify_affiliation=payload.verify_affiliation,
                max_stakeholders=payload.max_stakeholders_per_account,
                max_budget_usd=per_acct_budget,
            )
        except ValueError as exc:
            if "DAILY_SPEND_LIMIT_EXCEEDED" in str(exc):
                raise HTTPException(
                    status_code=429,
                    detail={"error_code": "DAILY_SPEND_LIMIT_EXCEEDED", "message": str(exc)},
                ) from exc
            warnings.append(f"{acct_item['canonical_name']}: {exc}")
            continue

        if res:
            total_cost = round(total_cost + float(res["estimated_cost_usd"]), 4)
            total_requests += int(res["provider_requests"])
            remaining_budget = max(0.0, round(payload.max_budget_usd - total_cost, 4))
            results.append(
                {
                    "account_id": acct_item["account_id"],
                    "canonical_name": acct_item["canonical_name"],
                    "newly_persisted_count": res["newly_persisted_count"],
                    "stakeholder_count": len(res["buying_committee"]["stakeholders"]),
                    "missing_roles_count": len(res["buying_committee"]["missing_roles"]),
                    "estimated_cost_usd": res["estimated_cost_usd"],
                    "warnings": res["warnings"],
                }
            )

    return {
        "mode": "mock" if payload.mock else "live",
        "accounts_processed": len(results),
        "total_provider_requests": total_requests,
        "total_estimated_cost_usd": total_cost,
        "max_budget_usd": payload.max_budget_usd,
        "warnings": warnings,
        "results": results,
    }
