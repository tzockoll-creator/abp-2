"""Tests for research outcome clarity, warning preservation, partial completion, targeted retries,
server-side pagination/counts, and unbounded streaming CSV export."""

from __future__ import annotations

import csv
import io
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import db
from app.pipeline import runner
from app.schemas import RawSignalItem


def _make_raw_item(
    *,
    source: str,
    account_name: str,
    urn: str,
    text: str,
    scope: str = "account",
    activity_type: str = "job_posting",
) -> RawSignalItem:
    return RawSignalItem(
        urn=urn,
        source=source,  # type: ignore[arg-type]
        scope=scope,  # type: ignore[arg-type]
        activity_type=activity_type,  # type: ignore[arg-type]
        target_account=account_name,
        title=f"{account_name} Initiative",
        text=text,
        post_url=f"https://example.com/{urn}",
        published_at=datetime.now(timezone.utc).isoformat(),
        contact_name=f"{account_name} Hiring Team" if scope == "account" else "Alex Rivera",
        contact_title="VP Supply Chain" if scope == "person" else "Hiring Manager",
        author_company=account_name,
        linkedin_url="" if scope == "account" else "https://www.linkedin.com/in/alex-rivera-test",
    )


def test_empty_source_results_finish_completed_not_failed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def empty_jobs(**kwargs: Any) -> tuple[list[RawSignalItem], dict[str, Any]]:
        return [], {"serper_requests": 2, "warnings": ["No ATS openings matched keywords"]}

    monkeypatch.setattr(runner, "collect_job_signals", empty_jobs)

    resp = client.post(
        "/api/scans?wait=true",
        json={
            "pitch_or_pain": "Automated freight invoice reconciliation and exception alerts",
            "target_accounts": ["Academy Sports"],
            "sources": ["jobs"],
            "mock": True,
        },
    )
    assert resp.status_code == 200
    scan = resp.json()
    assert scan["status"] == "completed"
    assert "no matching findings" in (scan["step_detail"] or "").lower()
    stats = scan["stats"]
    assert stats["source_results"]["jobs"]["status"] == "empty"
    assert stats["source_results"]["jobs"]["items_collected"] == 0
    assert stats["source_warnings"]["jobs"] == ["No ATS openings matched keywords"]
    assert stats["source_results"]["jobs"]["warnings"] == ["No ATS openings matched keywords"]


def test_all_sources_failing_marks_scan_failed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing_jobs(**kwargs: Any) -> tuple[list[RawSignalItem], dict[str, Any]]:
        raise RuntimeError("ATS search upstream 503")

    monkeypatch.setattr(runner, "collect_job_signals", failing_jobs)

    resp = client.post(
        "/api/scans?wait=true",
        json={
            "pitch_or_pain": "Automated freight invoice reconciliation and exception alerts",
            "target_accounts": ["Academy Sports"],
            "sources": ["jobs"],
            "mock": True,
        },
    )
    assert resp.status_code == 200
    scan = resp.json()
    assert scan["status"] == "failed"
    assert "503" in (scan["error_message"] or "")
    assert scan["stats"]["source_results"]["jobs"]["status"] == "failed"
    assert "503" in (scan["stats"]["source_errors"]["jobs"] or "")


def test_partial_completion_preserves_warnings_and_supports_targeted_retry(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    call_counts = {"linkedin": 0, "jobs": 0}
    jobs_should_fail = {"value": True}

    async def ok_linkedin(**kwargs: Any) -> tuple[list[RawSignalItem], dict[str, Any]]:
        call_counts["linkedin"] += 1
        item = _make_raw_item(
            source="linkedin",
            scope="person",
            activity_type="post",
            account_name="Academy Sports",
            urn="urn:li:activity:partial-test-1",
            text=(
                "We are actively evaluating automated freight invoice reconciliation tools "
                "at Academy Sports because our finance team spends 20 hours every week manually "
                "matching carrier bills of lading in spreadsheets."
            ),
        )
        return [item], {
            "apify_actor_runs": 1,
            "warnings": ["Rate limit softened batch 2; partial LinkedIn pages returned"],
        }

    async def flaky_jobs(**kwargs: Any) -> tuple[list[RawSignalItem], dict[str, Any]]:
        call_counts["jobs"] += 1
        if jobs_should_fail["value"]:
            raise RuntimeError("Serper gateway timeout")
        item = _make_raw_item(
            source="jobs",
            scope="account",
            activity_type="job_posting",
            account_name="Academy Sports",
            urn="job:academy:retry-1",
            text=(
                "Academy Sports is hiring a Supply Chain Systems Lead to replace manual freight "
                "invoice reconciliation and build automated shipment exception workflows."
            ),
        )
        return [item], {
            "serper_requests": 1,
            "warnings": ["1 ATS listing lacked a posted date"],
        }

    monkeypatch.setattr(runner, "collect_linkedin_signals", ok_linkedin)
    monkeypatch.setattr(runner, "collect_job_signals", flaky_jobs)

    # 1. Initial scan finishes as 'partial' with preserved warnings
    create_resp = client.post(
        "/api/scans?wait=true",
        json={
            "pitch_or_pain": "Automated freight invoice reconciliation and exception alerts",
            "target_accounts": ["Academy Sports"],
            "sources": ["linkedin", "jobs"],
            "mock": True,
        },
    )
    assert create_resp.status_code == 200
    scan = create_resp.json()
    scan_id = scan["id"]

    assert scan["status"] == "partial"
    assert call_counts == {"linkedin": 1, "jobs": 1}
    stats = scan["stats"]
    assert stats["source_results"]["linkedin"]["status"] == "succeeded"
    assert stats["source_results"]["jobs"]["status"] == "failed"
    assert "Serper gateway timeout" in stats["source_errors"]["jobs"]
    assert stats["source_warnings"]["linkedin"] == [
        "Rate limit softened batch 2; partial LinkedIn pages returned"
    ]

    initial_signals = client.get("/api/signals", params={"scan_id": scan_id}).json()
    assert len(initial_signals) == 1
    assert initial_signals[0]["source"] == "linkedin"

    # 2. Targeted retry auto-selects only the failed 'jobs' source and promotes to 'completed'
    jobs_should_fail["value"] = False
    retry_resp = client.post(f"/api/scans/{scan_id}/retry?wait=true", json={})
    assert retry_resp.status_code == 200
    retried = retry_resp.json()

    assert retried["status"] == "completed"
    # LinkedIn was NOT re-run; only jobs was retried
    assert call_counts == {"linkedin": 1, "jobs": 2}
    retried_stats = retried["stats"]
    assert retried_stats["source_results"]["linkedin"]["status"] == "succeeded"
    assert retried_stats["source_results"]["jobs"]["status"] == "succeeded"
    assert "jobs" not in retried_stats["source_errors"]
    # Warnings from BOTH the original linkedin run and retried jobs run are preserved
    assert retried_stats["source_warnings"]["linkedin"] == [
        "Rate limit softened batch 2; partial LinkedIn pages returned"
    ]
    assert retried_stats["source_warnings"]["jobs"] == ["1 ATS listing lacked a posted date"]

    merged_signals = client.get("/api/signals", params={"scan_id": scan_id}).json()
    assert len(merged_signals) == 2
    assert {s["source"] for s in merged_signals} == {"linkedin", "jobs"}


def test_legacy_db_migrates_scans_status_check_for_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "legacy.db"
    monkeypatch.setenv("SIGNAL_WATCH_DB_PATH", str(db_file))

    # Build a legacy scans table WITHOUT 'partial' in CHECK constraint
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE scans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_name TEXT NOT NULL,
            account_domain TEXT,
            target_accounts_json TEXT NOT NULL DEFAULT '[]',
            territory_or_focus TEXT,
            enabled_sources_json TEXT NOT NULL DEFAULT '["linkedin"]',
            pitch_or_pain TEXT NOT NULL,
            search_queries_json TEXT NOT NULL DEFAULT '[]',
            target_titles_json TEXT NOT NULL DEFAULT '[]',
            pain_indicators_json TEXT NOT NULL DEFAULT '[]',
            enrich_winners INTEGER NOT NULL DEFAULT 0,
            mode TEXT NOT NULL CHECK (mode IN ('mock', 'live')),
            status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed')),
            current_step TEXT NOT NULL DEFAULT 'queued',
            step_detail TEXT,
            stats_json TEXT NOT NULL DEFAULT '{}',
            error_message TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO scans (account_name, pitch_or_pain, mode, status, created_at)
        VALUES ('Legacy Co', 'Invoice automation', 'mock', 'completed', '2026-01-01T00:00:00Z')
        """
    )
    conn.commit()
    conn.close()

    # Running init_db must migrate the constraint cleanly while keeping existing rows
    db.init_db()
    existing = db.get_scan(1)
    assert existing is not None
    assert existing["account_name"] == "Legacy Co"

    db.update_scan_progress(1, status="partial", step_detail="Migrated partial status")
    updated = db.get_scan(1)
    assert updated is not None
    assert updated["status"] == "partial"


def _seed_many_signals(
    scan_id: int,
    records: list[tuple[str, float, str]],
) -> None:
    """Seed (source, confidence, status) rows directly for pagination & CSV stress tests."""
    inserted_contacts = db.insert_contacts(
        scan_id,
        [
            {
                "name": "Jordan Lee",
                "title": "VP Operations",
                "company": "Acme Logistics",
                "linkedin_url": "https://www.linkedin.com/in/jordan-lee-seed",
            }
        ],
    )
    contact_id = inserted_contacts[0]["id"]
    activities: list[dict[str, Any]] = []
    evaluations: list[dict[str, Any]] = []
    for idx, (source, confidence, status) in enumerate(records):
        urn = f"seed:{scan_id}:{idx}"
        scope = "person" if source == "linkedin" else "account"
        activities.append(
            {
                "urn": urn,
                "contact_id": contact_id,
                "source": source,
                "scope": scope,
                "account_name": "Acme Logistics",
                "item_title": f"Item #{idx}",
                "activity_type": "post" if source == "linkedin" else "job_posting",
                "text": f"Seeded evidence text #{idx} for {source} with status {status}.",
                "post_url": f"https://example.com/seed/{idx}",
                "published_at": "2026-12-01T12:00:00Z",
            }
        )
        evaluations.append(
            {
                "activity_urn": urn,
                "source": source,
                "scope": scope,
                "is_relevant": True,
                "confidence": confidence,
                "signal_type": "Acute Workflow Pain",
                "reasoning": f"Reason #{idx}",
                "evidence_quote": f"Seeded evidence text #{idx}",
                "quote_verified": True,
                "suggested_angle": f"Angle #{idx}",
                "linkedin_note": f"Note #{idx}",
                "status": status,
            }
        )
    db.upsert_activities(activities)
    db.insert_signals(scan_id, evaluations)


def test_server_side_filtering_accurate_counts_and_deterministic_pagination(
    client: TestClient,
) -> None:
    scan_id = db.create_scan(
        account_name="Acme Logistics",
        account_domain=None,
        pitch_or_pain="Freight reconciliation",
        mode="mock",
        enabled_sources=["linkedin", "jobs", "sec_edgar"],
    )
    records = [
        ("linkedin", 0.95, "new"),
        ("linkedin", 0.92, "new"),
        ("jobs", 0.90, "new"),
        ("jobs", 0.88, "queued"),
        ("sec_edgar", 0.86, "queued"),
        ("linkedin", 0.84, "reviewed"),
        ("jobs", 0.84, "reviewed"),  # tie on confidence -> deterministic tiebreak by id DESC
        ("sec_edgar", 0.82, "actioned"),
        ("linkedin", 0.80, "actioned"),
        ("jobs", 0.78, "dismissed"),
        ("linkedin", 0.76, "new"),
        ("sec_edgar", 0.75, "actioned"),
    ]
    _seed_many_signals(scan_id, records)

    # Walk all pages with limit=4 (All Statuses)
    collected_ids: list[int] = []
    offset = 0
    while True:
        resp = client.get(
            "/api/signals/page",
            params={"scan_id": scan_id, "limit": 4, "offset": offset},
        )
        assert resp.status_code == 200
        page = resp.json()
        assert page["total"] == 12
        assert page["status_counts"] == {
            "all": 12,
            "new": 4,
            "queued": 2,
            "reviewed": 2,
            "actioned": 3,
            "dismissed": 1,
        }
        assert page["source_counts"] == {"linkedin": 5, "jobs": 4, "sec_edgar": 3}

        for item in page["items"]:
            collected_ids.append(item["id"])
        if not page["has_more"]:
            break
        offset += 4

    # Non-overlapping, complete, deterministically ordered
    assert len(collected_ids) == 12
    assert len(set(collected_ids)) == 12

    # Server-side status='actioned' filter returns exact 3 rows even with limit=2
    act_page_1 = client.get(
        "/api/signals/page",
        params={"scan_id": scan_id, "status": "actioned", "limit": 2, "offset": 0},
    ).json()
    assert act_page_1["total"] == 3
    assert len(act_page_1["items"]) == 2
    assert act_page_1["has_more"] is True
    assert all(i["status"] == "actioned" for i in act_page_1["items"])
    # source_counts reflect active status='actioned' filter (1 linkedin, 2 sec_edgar)
    assert act_page_1["source_counts"] == {"linkedin": 1, "sec_edgar": 2}
    # status_counts still report all statuses across the scan
    assert act_page_1["status_counts"]["actioned"] == 3
    assert act_page_1["status_counts"]["all"] == 12

    act_page_2 = client.get(
        "/api/signals/page",
        params={"scan_id": scan_id, "status": "actioned", "limit": 2, "offset": 2},
    ).json()
    assert len(act_page_2["items"]) == 1
    assert act_page_2["has_more"] is False
    assert act_page_2["items"][0]["id"] not in {i["id"] for i in act_page_1["items"]}


def test_streaming_csv_export_exceeds_500_rows_without_truncation(client: TestClient) -> None:
    scan_id = db.create_scan(
        account_name="High Volume Corp",
        account_domain=None,
        pitch_or_pain="Invoice automation",
        mode="mock",
        enabled_sources=["linkedin", "jobs"],
    )
    records = [
        ("linkedin" if i % 2 == 0 else "jobs", 0.85, "actioned" if i < 15 else "new")
        for i in range(550)
    ]
    _seed_many_signals(scan_id, records)

    # Full export must stream all 550 matching rows (+ 1 header)
    resp = client.get("/api/signals/export.csv", params={"scan_id": scan_id})
    assert resp.status_code == 200
    assert "text/csv" in resp.headers["content-type"]

    reader = list(csv.reader(io.StringIO(resp.text)))
    assert reader[0][0] == "signal_id"
    assert len(reader) == 551  # 1 header + 550 data rows

    # Filtered export (status=actioned) must return exact 15 rows (+ 1 header)
    filtered_resp = client.get(
        "/api/signals/export.csv",
        params={"scan_id": scan_id, "status": "actioned"},
    )
    assert filtered_resp.status_code == 200
    filtered_rows = list(csv.reader(io.StringIO(filtered_resp.text)))
    assert len(filtered_rows) == 16
