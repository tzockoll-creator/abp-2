"""Resilient Gemini API call helper with exponential backoff and model fallback."""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Awaitable, Callable, Optional, TypeVar

from app.config import GEMINI_FALLBACK_MODELS

logger = logging.getLogger("signal_watch.gemini")

T = TypeVar("T")
ProgressCallback = Callable[[str], Awaitable[None] | None]

TRANSIENT_MARKERS = (
    "503",
    "unavailable",
    "429",
    "resource_exhausted",
    "overloaded",
    "high demand",
    "deadline_exceeded",
    "504",
    "500",
    "internal",
    "timeout",
    "temporarily",
)


def is_transient_gemini_error(exc: Exception) -> bool:
    msg = f"{type(exc).__name__}: {exc}".lower()
    return any(marker in msg for marker in TRANSIENT_MARKERS)


async def _emit(cb: Optional[ProgressCallback], message: str) -> None:
    if not cb:
        return
    res = cb(message)
    if asyncio.iscoroutine(res):
        await res


def _build_model_chain(primary_model: str) -> list[str]:
    chain: list[str] = []
    for m in (primary_model, *GEMINI_FALLBACK_MODELS):
        clean = (m or "").strip()
        if clean and clean not in chain:
            chain.append(clean)
    return chain


async def call_gemini_with_retry(
    fn: Callable[[str], T],
    *,
    primary_model: str,
    label: str = "Gemini",
    max_attempts_per_model: int = 3,
    base_delay_seconds: float = 2.0,
    progress_cb: Optional[ProgressCallback] = None,
) -> T:
    """
    Runs synchronous Gemini SDK function `fn(model_name)` in a worker thread with:
    - Exponential backoff on transient 503/429/500/timeout errors
    - Automatic failover across `GEMINI_FALLBACK_MODELS` if the primary model
      remains unavailable under load.
    """
    models = _build_model_chain(primary_model)
    last_exc: Optional[Exception] = None

    for model_idx, model_name in enumerate(models):
        for attempt in range(1, max_attempts_per_model + 1):
            try:
                return await asyncio.to_thread(fn, model_name)
            except Exception as exc:
                last_exc = exc
                if not is_transient_gemini_error(exc):
                    # Non-transient error (e.g. 404 unsupported model) -> try next fallback if available
                    if model_idx < len(models) - 1 and ("404" in str(exc) or "not_found" in str(exc).lower()):
                        logger.warning("%s model %s not found; failing over.", label, model_name)
                        break
                    raise

                if attempt < max_attempts_per_model:
                    delay = min(30.0, base_delay_seconds * (2 ** (attempt - 1))) + random.uniform(0.0, 0.75)
                    await _emit(
                        progress_cb,
                        f"{label}: {model_name} busy (retry {attempt}/{max_attempts_per_model} in {int(delay)}s)...",
                    )
                    logger.warning(
                        "%s transient error on %s (attempt %d/%d): %s",
                        label,
                        model_name,
                        attempt,
                        max_attempts_per_model,
                        exc,
                    )
                    await asyncio.sleep(delay)
                elif model_idx < len(models) - 1:
                    next_model = models[model_idx + 1]
                    await _emit(
                        progress_cb,
                        f"{label}: {model_name} overloaded, switching to {next_model}...",
                    )
                    logger.warning(
                        "%s failing over from %s to %s after %d attempts.",
                        label,
                        model_name,
                        next_model,
                        attempt,
                    )
                    break

    assert last_exc is not None
    raise last_exc
