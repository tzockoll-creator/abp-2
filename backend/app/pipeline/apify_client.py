"""Shared async Apify actor execution, run-ID persistence, resumption, and cancellation helper."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, Optional

import httpx

from app.config import APIFY_BASE_URL, APIFY_MAX_WAIT_SECONDS

ProgressCallback = Callable[[str], Awaitable[None] | None]
ProviderRunCallback = Callable[[dict[str, Any]], Awaitable[None] | None]
CancelCheckCallback = Callable[[], bool]

APIFY_HTTP_LIMITS = httpx.Limits(max_keepalive_connections=4, keepalive_expiry=15.0)
MAX_CONSECUTIVE_POLL_ERRORS = 10
MAX_DATASET_FETCH_ATTEMPTS = 3
TRANSIENT_HTTP_STATUSES = {429, 500, 502, 503, 504}


class ScanCancelledError(RuntimeError):
    """Raised when a scan is cancelled cleanly mid-execution."""


async def emit_progress(cb: Optional[ProgressCallback], message: str) -> None:
    if not cb:
        return
    maybe_coro = cb(message)
    if asyncio.iscoroutine(maybe_coro):
        await maybe_coro


async def _emit_provider_run(cb: Optional[ProviderRunCallback], info: dict[str, Any]) -> None:
    if not cb:
        return
    maybe_coro = cb(info)
    if asyncio.iscoroutine(maybe_coro):
        await maybe_coro


def _extract_apify_error(resp: httpx.Response) -> str:
    detail = resp.text.strip()
    try:
        err_json = resp.json()
        if isinstance(err_json, dict):
            err_obj = err_json.get("error")
            if isinstance(err_obj, dict) and err_obj.get("message"):
                detail = str(err_obj["message"])
            elif err_json.get("message"):
                detail = str(err_json["message"])
    except Exception:
        pass
    return detail or resp.reason_phrase or f"HTTP {resp.status_code}"


async def _best_effort_abort_run(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    run_id: str,
) -> None:
    try:
        await client.post(f"{APIFY_BASE_URL}/actor-runs/{run_id}/abort", headers=headers, timeout=10.0)
    except Exception:
        pass


async def run_apify_actor_async(
    client: httpx.AsyncClient,
    token: str,
    actor_slug: str,
    payload: dict[str, Any],
    *,
    label: str,
    progress_cb: Optional[ProgressCallback] = None,
    poll_interval: float = 3.0,
    max_wait_seconds: float = APIFY_MAX_WAIT_SECONDS,
    existing_run_id: Optional[str] = None,
    existing_dataset_id: Optional[str] = None,
    on_run_started: Optional[ProviderRunCallback] = None,
    cancel_check: Optional[CancelCheckCallback] = None,
) -> list[dict[str, Any]]:
    """
    Starts (or resumes via `existing_run_id`) an Apify actor run and fetches its dataset items.
    When `existing_run_id` is supplied, skips `POST /acts/{actor}/runs` to avoid creating
    duplicate paid provider jobs during crash/restart recovery.
    """
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    if cancel_check and cancel_check():
        raise ScanCancelledError(f"Cancelled before Apify {label}")

    run_id: Optional[str] = existing_run_id
    dataset_id: Optional[str] = existing_dataset_id
    status = "RUNNING"
    terminal_states = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}

    if run_id:
        await emit_progress(progress_cb, f"Apify {label}: resuming existing run {run_id}...")
        # Check current run status immediately before waiting
        try:
            check_resp = await client.get(
                f"{APIFY_BASE_URL}/actor-runs/{run_id}",
                headers=headers,
                timeout=30.0,
            )
            if check_resp.is_success:
                check_data = check_resp.json().get("data") or {}
                status = str(check_data.get("status") or "RUNNING")
                dataset_id = check_data.get("defaultDatasetId") or dataset_id
        except httpx.TransportError:
            # Fall into normal polling loop with retry tolerance
            status = "RUNNING"
    else:
        start_url = f"{APIFY_BASE_URL}/acts/{actor_slug}/runs"
        try:
            start_resp = await client.post(start_url, headers=headers, json=payload, timeout=30.0)
        except httpx.TransportError as exc:
            raise RuntimeError(
                f"Apify actor {actor_slug} failed to start ({type(exc).__name__}: {exc or 'network timeout'})"
            ) from exc

        if start_resp.is_error:
            raise RuntimeError(
                f"Apify actor {actor_slug} failed to start ({start_resp.status_code}): "
                f"{_extract_apify_error(start_resp)}"
            )

        run_data = start_resp.json().get("data") or {}
        run_id = run_data.get("id")
        dataset_id = run_data.get("defaultDatasetId")
        status = str(run_data.get("status") or "RUNNING")

        if not run_id:
            return []

        await _emit_provider_run(
            on_run_started,
            {
                "provider": "apify",
                "actor": actor_slug,
                "run_id": run_id,
                "dataset_id": dataset_id,
                "status": status,
                "label": label,
            },
        )

    started_at = time.monotonic()
    elapsed = 0.0
    consecutive_poll_errors = 0

    while status not in terminal_states and elapsed < max_wait_seconds:
        if cancel_check and cancel_check():
            if run_id:
                await _best_effort_abort_run(client, headers, run_id)
                await _emit_provider_run(
                    on_run_started,
                    {
                        "provider": "apify",
                        "actor": actor_slug,
                        "run_id": run_id,
                        "dataset_id": dataset_id,
                        "status": "ABORTED",
                        "label": label,
                    },
                )
            raise ScanCancelledError(f"Cancelled during Apify {label}")

        await asyncio.sleep(poll_interval)
        elapsed = time.monotonic() - started_at

        if cancel_check and cancel_check():
            if run_id:
                await _best_effort_abort_run(client, headers, run_id)
            raise ScanCancelledError(f"Cancelled during Apify {label}")

        try:
            poll_resp = await client.get(
                f"{APIFY_BASE_URL}/actor-runs/{run_id}",
                headers=headers,
                timeout=30.0,
            )
        except httpx.TransportError as exc:
            consecutive_poll_errors += 1
            await emit_progress(
                progress_cb,
                f"Apify {label}: poll hiccup ({type(exc).__name__}), retrying ({consecutive_poll_errors}/{MAX_CONSECUTIVE_POLL_ERRORS})...",
            )
            if consecutive_poll_errors >= MAX_CONSECUTIVE_POLL_ERRORS:
                raise RuntimeError(
                    f"Apify {label} ({actor_slug}) polling failed after {consecutive_poll_errors} "
                    f"network errors ({type(exc).__name__})."
                ) from exc
            continue

        if poll_resp.status_code in TRANSIENT_HTTP_STATUSES:
            consecutive_poll_errors += 1
            await emit_progress(
                progress_cb,
                f"Apify {label}: transient HTTP {poll_resp.status_code}, retrying ({consecutive_poll_errors}/{MAX_CONSECUTIVE_POLL_ERRORS})...",
            )
            if consecutive_poll_errors >= MAX_CONSECUTIVE_POLL_ERRORS:
                raise RuntimeError(
                    f"Apify status poll failed ({poll_resp.status_code}): "
                    f"{_extract_apify_error(poll_resp)}"
                )
            continue

        consecutive_poll_errors = 0
        if poll_resp.is_error:
            raise RuntimeError(
                f"Apify status poll failed ({poll_resp.status_code}): "
                f"{_extract_apify_error(poll_resp)}"
            )
        poll_data = poll_resp.json().get("data") or {}
        status = str(poll_data.get("status") or "RUNNING")
        dataset_id = poll_data.get("defaultDatasetId") or dataset_id
        await emit_progress(progress_cb, f"Apify {label}: {status.lower()} ({int(elapsed)}s)")

    await _emit_provider_run(
        on_run_started,
        {
            "provider": "apify",
            "actor": actor_slug,
            "run_id": run_id,
            "dataset_id": dataset_id,
            "status": status,
            "label": label,
        },
    )

    if status not in terminal_states:
        raise RuntimeError(
            f"Apify actor {actor_slug} timed out after {int(elapsed)}s (last status: '{status}')."
        )
    if status != "SUCCEEDED" or not dataset_id:
        raise RuntimeError(f"Apify actor {actor_slug} finished with status '{status}'.")

    last_fetch_exc: Optional[Exception] = None
    for attempt in range(1, MAX_DATASET_FETCH_ATTEMPTS + 1):
        try:
            items_resp = await client.get(
                f"{APIFY_BASE_URL}/datasets/{dataset_id}/items",
                headers=headers,
                params={"clean": "true"},
                timeout=60.0,
            )
            if items_resp.is_error:
                raise RuntimeError(
                    f"Apify dataset fetch failed ({items_resp.status_code}): "
                    f"{_extract_apify_error(items_resp)}"
                )
            items = items_resp.json()
            return items if isinstance(items, list) else []
        except httpx.TransportError as exc:
            last_fetch_exc = exc
            if attempt < MAX_DATASET_FETCH_ATTEMPTS:
                await asyncio.sleep(2.0)
                continue

    raise RuntimeError(
        f"Apify {label} dataset fetch failed after {MAX_DATASET_FETCH_ATTEMPTS} attempts "
        f"({type(last_fetch_exc).__name__ if last_fetch_exc else 'TransportError'})."
    ) from last_fetch_exc
