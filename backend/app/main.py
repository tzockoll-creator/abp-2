"""FastAPI application and agent-ready REST routes for signal-watch."""

from __future__ import annotations

import asyncio
import csv
import io
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware

from app import db
from app.config import get_settings
from app.pipeline.runner import run_scan_pipeline
from app.schemas import (
    HealthResponse,
    ScanCreateRequest,
    ScanDetailResponse,
    ScanSummaryResponse,
    SignalPatchRequest,
    SignalResponse,
    SignalScope,
    SignalSource,
    SignalStatus,
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    db.init_db()
    yield


app = FastAPI(
    title="signal-watch API",
    version="2.1.0",
    description=(
        "Local Multi-Source Pain-First B2B buying-signal engine and agent-ready API. "
        "Collects account & person signals across LinkedIn, ATS Job Postings, Executive News & "
        "Engineering Blogs, SEC EDGAR / Earnings Calls, Conference Talks & YouTube, and GitHub, "
        "enforcing precision target-account & negative-persona pre-filters and Gemini scoring."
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
    mode = "mock" if payload.mock else "live"
    target_accounts = payload.resolved_target_accounts()
    display_account = payload.resolved_display_account_name()
    selected_sources = list(payload.sources)

    if payload.reuse_within_hours is not None:
        existing = db.find_recent_matching_scan(
            account_name=display_account,
            pitch_or_pain=payload.pitch_or_pain,
            mode=mode,
            within_hours=payload.reuse_within_hours,
            target_accounts=target_accounts,
            territory_or_focus=payload.territory_or_focus,
            enabled_sources=selected_sources,
        )
        if existing:
            if wait and existing["status"] in ("queued", "running"):
                for _ in range(60):
                    await asyncio.sleep(1.0)
                    refreshed = db.get_scan(existing["id"])
                    if refreshed and refreshed["status"] in ("completed", "failed"):
                        refreshed["reused_existing"] = True
                        response.status_code = 200
                        return ScanDetailResponse(**refreshed)
            response.status_code = 200
            return ScanDetailResponse(**existing)

    if not payload.mock:
        settings = get_settings()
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

    scan_id = db.create_scan(
        account_name=display_account,
        account_domain=payload.account_domain,
        pitch_or_pain=payload.pitch_or_pain,
        mode=mode,
        target_accounts=target_accounts,
        territory_or_focus=payload.territory_or_focus,
        enabled_sources=selected_sources,
        enrich_winners=payload.enrich_winners,
    )

    if wait:
        completed_scan = await run_scan_pipeline(
            scan_id,
            sources=selected_sources,
            github_orgs=payload.github_orgs,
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
        github_orgs=payload.github_orgs,
        max_posts_per_query=payload.max_posts_per_query,
        max_age_days=payload.max_age_days,
        include_comments=payload.include_comments,
        enrich_winners=payload.enrich_winners,
    )
    created = db.get_scan(scan_id)
    if not created:
        raise HTTPException(status_code=500, detail="Failed to initialize scan.")
    return ScanDetailResponse(**created)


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
    summary="Get full details, search queries, backed-in contacts, and live progress for a scan",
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
    summary="Query surfaced buying signals filtered by scan, account, source, scope, confidence, and status",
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
    )
    return [SignalResponse(**r) for r in rows]


@app.get(
    "/api/signals/export.csv",
    operation_id="export_signals_csv",
    summary="Export filtered buying signals as CSV for Clay, Apollo, HubSpot, or Sheets",
)
def export_signals_csv_endpoint(
    scan_id: Optional[int] = Query(default=None),
    source: Optional[SignalSource] = Query(default=None),
    scope: Optional[SignalScope] = Query(default=None),
    min_confidence: float = Query(default=0.0, ge=0.0, le=1.0),
    status: Optional[SignalStatus] = Query(default=None),
    relevant_only: bool = Query(default=False),
) -> Response:
    rows = db.list_signals(
        scan_id=scan_id,
        source=source,
        scope=scope,
        min_confidence=min_confidence,
        status=status,
        relevant_only=relevant_only,
        limit=500,
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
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
    )
    for r in rows:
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

    filename = f"signal-watch-scan-{scan_id}.csv" if scan_id else "signal-watch-signals.csv"
    return Response(
        content=buf.getvalue(),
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
