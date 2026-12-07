# `signal-watch` Agent Integration Playbook (`AGENTS.md`)

This document defines how autonomous GTM / buyer-discovery agents should interact with the `signal-watch` Pain-First backend (`http://localhost:8000`, OpenAPI spec at `http://localhost:8000/openapi.json`).

---

## 1. Pre-Flight Check (`get_health_and_budget`)

Before running live scans, check API key readiness and remaining daily live-scan budget:

```http
GET http://localhost:8000/api/health
```

Response fields:
- `live_ready` (`bool`): `true` only when `GEMINI_API_KEY` and `APIFY_API_TOKEN` are configured.
- `remaining_live_scans_today` (`int`): Remaining scans before hitting `MAX_DAILY_LIVE_SCANS`.

---

## 2. Single-Call Synchronous Pain-First Scan (`create_scan` with `?wait=true`)

`signal-watch` uses a **Pain-First** funnel: provide `pitch_or_pain` and optionally scope to a single `account_name`, a **Book of Business** (`target_accounts`, up to 20 companies), or leave accounts empty for a **Market-Wide** pain search. Pass `?wait=true` and `reuse_within_hours=24` so the call blocks until all 5 stages finish and returns `top_signals` directly.

```http
POST http://localhost:8000/api/scans?wait=true
Content-Type: application/json

{
  "pitch_or_pain": "Automating three-way freight invoice reconciliation and shipment exception alerts",
  "target_accounts": ["Academy Sports", "H-E-B", "Sysco", "Dell"],
  "territory_or_focus": "Texas",
  "max_posts_per_query": 15,
  "include_comments": true,
  "enrich_winners": false,
  "max_age_days": 90,
  "reuse_within_hours": 24,
  "mock": false
}
```

- Omit `target_accounts` (and `account_name`) for a **Market-Wide** pain scan across all of LinkedIn.
- Set `enrich_winners: true` to run `harvestapi~linkedin-profile-scraper` (~$0.004/winner) on unique authors scoring `>= 0.75` for verified current title, company, and geographic location.

---

## 3. Querying & Ranking Signals Across Accounts (`list_signals`)

After scanning, retrieve top unreviewed buyer signals:

```http
GET http://localhost:8000/api/signals?min_confidence=0.80&status=new&relevant_only=true
```

Key fields on each returned `SignalResponse` for agent reasoning:
- `confidence` (`0.0`–`1.0`) & `signal_type`: Prioritize `"Active Evaluation"` and `"Acute Workflow Pain"` above `0.80`.
- `author_role_fit`: `"Decision Maker"` | `"Champion"` | `"Practitioner"` | `"Vendor/Agency"` | `"Unknown"` (vendors/agencies are automatically demoted).
- `contact_title`, `contact_company`, `contact_location`, & `persona_rationale`: Backed out of the post/comment author (and verified via profile enrichment when `enrich_winners=true`).
- `reasoning`: 1-sentence explanation of why Gemini scored the activity at that level.
- `evidence_quote` & `quote_verified`: When `quote_verified == true`, `evidence_quote` is deterministically guaranteed to be a verbatim substring of `activity_text`—safe to reference directly in outreach.
- `linkedin_note`: Pre-clamped to `<= 280` characters for LinkedIn connection requests.
- `suggested_angle`: 2–3 sentence cold email / DM opener.

---

## 4. Writing Back Agent Research & Workflow State (`update_signal`)

When an agent enriches a lead (e.g. verifies email, matches CRM record, or queues a draft), write back to `agent_notes` and transition `status` (`queued` | `reviewed` | `actioned` | `dismissed`):

```http
PATCH http://localhost:8000/api/signals/{signal_id}
Content-Type: application/json

{
  "status": "queued",
  "agent_notes": "Verified work email maya@company.com; HubSpot Contact ID 99241; drafted sequence."
}
```

---

## 5. Error Codes

- `400 MISSING_LIVE_KEYS`: Switch to `mock: true` or notify the user which keys are missing in `.env`.
- `429 DAILY_BUDGET_EXCEEDED`: Stop scheduling live scans for the day or ask user to raise `MAX_DAILY_LIVE_SCANS`.
- `404 SCAN_NOT_FOUND` / `SIGNAL_NOT_FOUND`: Invalid resource ID.
