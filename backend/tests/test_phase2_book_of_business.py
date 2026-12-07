"""Phase 2 Acceptance Tests: Persistent Book of Business, CSV Import, Coverage & Legacy Migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app import accounts as accounts_store
from app import db
from app.migrations import MIGRATIONS, list_applied_migrations


def test_durable_account_crud_parent_subsidiary_and_zero_signal_preservation(
    client: TestClient,
) -> None:
    # Create parent account
    parent_resp = client.post(
        "/api/accounts",
        json={
            "canonical_name": "Keurig Dr Pepper",
            "original_name": "DPS Holdings Inc.",
            "crm_id": "SF-001",
            "domain": "https://www.keurigdrpepper.com/",
            "source_identifiers": {"ticker": "KDP", "sec_cik": "0001418135", "github_org": "kdp-eng"},
            "industry": "Beverages & Distribution",
            "company_size": "28,000+",
            "geography": "Frisco, TX",
            "business_context": "Post-merger ERP and logistics consolidation.",
            "known_technologies": [
                {"name": "SAP ERP", "category": "ERP", "source": "job_posting", "verified_at": "2026-11-01"}
            ],
            "owner": "Taylor Brooks",
            "territory": "Texas",
            "notes": "Priority FY27 account",
            "existing_relationships": "Warm intro via board advisor",
            "opportunity_context": "Open discovery on freight reconciliation",
        },
    )
    assert parent_resp.status_code == 201
    parent = parent_resp.json()
    assert parent["account_uid"]
    assert parent["domain"] == "keurigdrpepper.com"
    assert parent["original_name"] == "DPS Holdings Inc."
    assert parent["signal_count"] == 0
    assert parent["coverage"]["linkedin"]["status"] == "pending"

    # Create subsidiary referencing parent
    sub_resp = client.post(
        "/api/accounts",
        json={
            "canonical_name": "Dr Pepper Snapple Distribution",
            "crm_id": "SF-002",
            "domain": "dpsdistribution.example.com",
            "parent_account_id": parent["id"],
            "territory": "Texas",
        },
    )
    assert sub_resp.status_code == 201
    sub = sub_resp.json()
    assert sub["parent_account_id"] == parent["id"]
    assert sub["parent_account_name"] == "Keurig Dr Pepper"

    # Duplicate CRM ID returns 409
    dup_resp = client.post(
        "/api/accounts",
        json={"canonical_name": "Other Co", "crm_id": "SF-001"},
    )
    assert dup_resp.status_code == 409

    # Both accounts (including 0-signal accounts) appear in list
    listed = client.get("/api/accounts").json()
    assert listed["total"] == 2
    by_id = {a["id"]: a for a in listed["items"]}
    assert by_id[parent["id"]]["subsidiary_count"] == 1
    assert by_id[sub["id"]]["signal_count"] == 0

    # Patch account notes & technologies
    patched = client.patch(
        f"/api/accounts/{parent['id']}",
        json={"notes": "Updated Q4 notes", "known_technologies": ["SAP ERP", "Snowflake"]},
    )
    assert patched.status_code == 200
    assert patched.json()["notes"] == "Updated Q4 notes"
    assert len(patched.json()["known_technologies"]) == 2


def test_csv_import_mapping_validation_idempotent_reimport_and_no_auto_merge_on_similar_names(
    client: TestClient,
) -> None:
    csv_v1 = "\n".join(
        [
            "Org Name,SFDC ID,Website,Parent Company,Sector,Rep,Patch,Stack,GH Slug",
            "Acme Holdings,CRM-100,acmeholdings.com,,Logistics,Alex,Texas,SAP;Snowflake,acme-hq",
            "Acme Freight West,CRM-101,acmefreight.com,Acme Holdings,Logistics,Alex,Texas,Oracle,",
            ",CRM-102,missingname.com,,Retail,Alex,Texas,,",  # error: missing name
            "Bad Domain Corp,CRM-103,not-a-valid-domain,,Retail,Alex,Texas,,",  # error: invalid domain
            "Dup CRM Row,CRM-100,dupcrm.com,,Retail,Alex,Texas,,",  # error: duplicate CRM ID in CSV
        ]
    )
    custom_mapping = {
        "canonical_name": "Org Name",
        "crm_id": "SFDC ID",
        "domain": "Website",
        "parent_account_name": "Parent Company",
        "industry": "Sector",
        "owner": "Rep",
        "territory": "Patch",
        "known_technologies": "Stack",
        "github_org": "GH Slug",
    }

    # 1. Preview catches all 3 row-level errors without mutating DB
    preview = client.post(
        "/api/accounts/import/preview",
        json={"csv_text": csv_v1, "column_mapping": custom_mapping},
    ).json()
    assert preview["summary"] == {
        "total_rows": 5,
        "to_create": 2,
        "to_update": 0,
        "ambiguous": 0,
        "errors": 3,
    }
    assert client.get("/api/accounts").json()["total"] == 0

    # 2. Commit creates valid rows & links parent/subsidiary cleanly
    commit1 = client.post(
        "/api/accounts/import/commit",
        json={"csv_text": csv_v1, "column_mapping": custom_mapping},
    ).json()
    assert commit1["created_count"] == 2
    assert commit1["updated_count"] == 0
    assert commit1["error_count"] == 3

    accts = client.get("/api/accounts").json()["items"]
    assert len(accts) == 2
    child = next(a for a in accts if a["canonical_name"] == "Acme Freight West")
    parent = next(a for a in accts if a["canonical_name"] == "Acme Holdings")
    assert child["parent_account_id"] == parent["id"]
    assert parent["source_identifiers"]["github_org"] == "acme-hq"

    # 3. Idempotent re-import updates existing rows without creating duplicates
    csv_v2 = "\n".join(
        [
            "Org Name,SFDC ID,Website,Parent Company,Sector,Rep,Patch,Stack,GH Slug",
            "Acme Holdings,CRM-100,acmeholdings.com,,Global Logistics,Jordan,Texas,SAP;Databricks,acme-hq",
            "Acme Freight West,CRM-101,acmefreight.com,Acme Holdings,Freight,Jordan,Texas,Oracle,",
        ]
    )
    commit2 = client.post(
        "/api/accounts/import/commit",
        json={"csv_text": csv_v2, "column_mapping": custom_mapping},
    ).json()
    assert commit2["created_count"] == 0
    assert commit2["updated_count"] == 2
    assert client.get("/api/accounts").json()["total"] == 2
    refreshed_parent = client.get(f"/api/accounts/{parent['id']}").json()
    assert refreshed_parent["owner"] == "Jordan"
    assert refreshed_parent["industry"] == "Global Logistics"

    # 4. Similar company name MUST NOT auto-merge -> flagged as explicit 'ambiguous'
    similar_csv = "account_name,territory\nAcme Freight,Texas\n"
    sim_preview = client.post(
        "/api/accounts/import/preview", json={"csv_text": similar_csv}
    ).json()
    assert sim_preview["summary"]["ambiguous"] == 1
    assert sim_preview["rows"][0]["action"] == "ambiguous"
    cand_ids = [c["id"] for c in sim_preview["rows"][0]["ambiguous_candidates"]]
    assert child["id"] in cand_ids

    # Committing WITHOUT resolution does NOT auto-merge or silently create
    unresolved_commit = client.post(
        "/api/accounts/import/commit", json={"csv_text": similar_csv}
    ).json()
    assert unresolved_commit["created_count"] == 0
    assert unresolved_commit["updated_count"] == 0
    assert unresolved_commit["unresolved_ambiguous_count"] == 1
    assert client.get("/api/accounts").json()["total"] == 2

    # Committing WITH explicit create_new resolution creates a distinct 3rd account
    resolved_commit = client.post(
        "/api/accounts/import/commit",
        json={
            "csv_text": similar_csv,
            "resolutions": {"1": {"action": "create_new"}},
        },
    ).json()
    assert resolved_commit["created_count"] == 1
    assert client.get("/api/accounts").json()["total"] == 3


def test_scan_with_durable_account_ids_updates_coverage_evidence_and_assessments(
    client: TestClient,
) -> None:
    a1 = client.post(
        "/api/accounts",
        json={"canonical_name": "Academy Sports", "domain": "academy.com", "territory": "Texas"},
    ).json()
    a2 = client.post(
        "/api/accounts",
        json={"canonical_name": "Quiet ZeroSignal Corp", "domain": "quietcorp.example.com", "territory": "Texas"},
    ).json()
    profile = client.post(
        "/api/product-profiles",
        json={
            "name": "Freight Automation ICP",
            "pitch_or_pain": "Automating freight invoice reconciliation and shipment exception alerts",
            "target_problems": ["Manual spreadsheet freight matching"],
            "target_personas": ["VP Supply Chain", "Corporate Controller"],
        },
    ).json()

    scan_resp = client.post(
        "/api/scans?wait=true",
        json={
            "pitch_or_pain": profile["pitch_or_pain"],
            "account_ids": [a1["id"], a2["id"]],
            "product_profile_id": profile["id"],
            "sources": ["linkedin", "jobs"],
            "mock": True,
        },
    )
    assert scan_resp.status_code == 200
    assert scan_resp.json()["status"] == "completed"

    # Both accounts preserved with updated coverage & freshness
    updated_a1 = client.get(f"/api/accounts/{a1['id']}").json()
    updated_a2 = client.get(f"/api/accounts/{a2['id']}").json()
    assert updated_a1["last_researched_at"] is not None
    assert updated_a2["last_researched_at"] is not None
    assert updated_a1["coverage"]["linkedin"]["status"] in ("succeeded", "empty")
    assert updated_a1["coverage"]["jobs"]["status"] in ("succeeded", "empty")
    assert updated_a1["coverage"]["github"]["status"] == "pending"  # not run in this scan

    # Evidence is separate from assessments and preserves hash, provenance, URL & timestamps
    ev_list = client.get(f"/api/accounts/{a1['id']}/evidence").json()
    assess_list = client.get(f"/api/accounts/{a1['id']}/assessments").json()
    assert len(ev_list) >= 1
    assert len(assess_list) >= 1
    assert ev_list[0]["content_hash"]
    assert ev_list[0]["source_url"]
    assert ev_list[0]["provenance"]["source"] in ("linkedin", "jobs")
    assert assess_list[0]["evidence_ids"]
    assert assess_list[0]["product_profile_id"] == profile["id"]
    assert assess_list[0]["scoring_method"] == "llm_classifier"
    assert assess_list[0]["scoring_version"] == "v2"


def test_populated_legacy_database_migrates_repeatably_preserving_all_history(
    tmp_path: Path, monkeypatch
) -> None:
    """Migration acceptance: populated legacy DB migrates cleanly and repeatably with 0 data loss."""
    db_file = tmp_path / "populated_legacy.db"
    monkeypatch.setenv("SIGNAL_WATCH_DB_PATH", str(db_file))

    # Build a populated Phase 1 legacy database (NO Phase 2 tables at all)
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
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
        );
        CREATE TABLE contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scan_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            title TEXT NOT NULL,
            company TEXT,
            location TEXT,
            persona_fit TEXT,
            linkedin_url TEXT NOT NULL,
            snippet TEXT,
            enriched INTEGER NOT NULL DEFAULT 0,
            last_checked_at TEXT
        );
        CREATE TABLE activities (
            urn TEXT PRIMARY KEY,
            contact_id INTEGER NOT NULL,
            activity_type TEXT NOT NULL CHECK (activity_type IN ('post', 'comment')),
            text TEXT NOT NULL,
            parent_post_text TEXT,
            post_url TEXT NOT NULL,
            published_at TEXT,
            fetched_at TEXT NOT NULL
        );
        CREATE TABLE signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scan_id INTEGER NOT NULL,
            activity_urn TEXT NOT NULL,
            is_relevant INTEGER NOT NULL,
            confidence REAL NOT NULL,
            signal_type TEXT NOT NULL,
            reasoning TEXT NOT NULL DEFAULT '',
            evidence_quote TEXT NOT NULL,
            quote_verified INTEGER NOT NULL DEFAULT 1,
            suggested_angle TEXT NOT NULL,
            linkedin_note TEXT NOT NULL DEFAULT '',
            agent_notes TEXT,
            dismiss_reason TEXT,
            status TEXT NOT NULL DEFAULT 'new',
            created_at TEXT NOT NULL
        );

        INSERT INTO scans (id, account_name, account_domain, target_accounts_json, territory_or_focus, pitch_or_pain, mode, status, current_step, created_at)
        VALUES (1, 'Northstar Freight', 'northstar.example.com', '["Northstar Freight"]', 'Texas', 'Freight invoice automation', 'live', 'completed', 'completed', '2026-10-01T12:00:00Z');

        INSERT INTO contacts (id, scan_id, name, title, company, location, linkedin_url, enriched)
        VALUES (10, 1, 'Dana Reyes', 'VP Supply Chain', 'Northstar Freight', 'Dallas, TX', 'https://www.linkedin.com/in/dana-reyes-legacy', 1);

        INSERT INTO activities (urn, contact_id, activity_type, text, post_url, published_at, fetched_at)
        VALUES ('urn:li:activity:legacy-1', 10, 'post', 'Our team spends 15 hours a week manually reconciling freight bills in spreadsheets.', 'https://linkedin.com/posts/legacy-1', '2026-09-28T10:00:00Z', '2026-10-01T12:00:00Z');

        INSERT INTO activities (urn, contact_id, activity_type, text, post_url, published_at, fetched_at)
        VALUES ('urn:li:activity:legacy-2', 10, 'comment', 'Great conference session last week in Dallas.', 'https://linkedin.com/posts/legacy-2', '2026-09-29T10:00:00Z', '2026-10-01T12:00:00Z');

        INSERT INTO signals (id, scan_id, activity_urn, is_relevant, confidence, signal_type, reasoning, evidence_quote, suggested_angle, agent_notes, dismiss_reason, status, created_at)
        VALUES (100, 1, 'urn:li:activity:legacy-1', 1, 0.91, 'Acute Workflow Pain', 'Manual freight matching', 'manually reconciling freight bills', 'Saw your freight note.', 'HubSpot Contact #99241', NULL, 'actioned', '2026-10-01T12:01:00Z');

        INSERT INTO signals (id, scan_id, activity_urn, is_relevant, confidence, signal_type, reasoning, evidence_quote, suggested_angle, agent_notes, dismiss_reason, status, created_at)
        VALUES (101, 1, 'urn:li:activity:legacy-2', 0, 0.20, 'Unrelated', 'Generic remark', 'Great conference session', 'N/A', NULL, 'Generic fluff', 'dismissed', '2026-10-01T12:01:00Z');
        """
    )
    conn.commit()
    conn.close()

    # Run init_db() TWICE to verify repeatable, idempotent migration
    db.init_db()
    db.init_db()

    with db.get_db() as check_conn:
        applied = list_applied_migrations(check_conn)
        assert [m["version"] for m in applied] == [v for v, _, _ in MIGRATIONS]

    # Legacy signals preserved 100% intact (status, agent_notes, dismiss_reason)
    sig100 = db.get_signal(100)
    sig101 = db.get_signal(101)
    assert sig100 is not None
    assert sig100["status"] == "actioned"
    assert sig100["agent_notes"] == "HubSpot Contact #99241"
    assert sig101 is not None
    assert sig101["status"] == "dismissed"
    assert sig101["dismiss_reason"] == "Generic fluff"

    # Durable Book of Business entities backfilled cleanly from legacy history
    acct_page = accounts_store.list_accounts()
    assert acct_page["total"] == 1
    acct = acct_page["items"][0]
    assert acct["canonical_name"] == "Northstar Freight"
    assert acct["domain"] == "northstar.example.com"
    assert acct["people_count"] == 1
    assert acct["evidence_count"] == 2
    assert acct["signal_count"] == 1  # 1 relevant assessment

    assessments = accounts_store.list_account_assessments(acct["id"])
    by_legacy = {a["legacy_signal_id"]: a for a in assessments}
    assert by_legacy[100]["status"] == "actioned"
    assert by_legacy[100]["agent_notes"] == "HubSpot Contact #99241"
    assert by_legacy[101]["status"] == "dismissed"
    assert by_legacy[101]["dismiss_reason"] == "Generic fluff"
