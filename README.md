# signal-watch

Local-hosted **Multi-Source, Pain-First** B2B buying-signal discovery engine and agent-ready API.

Instead of guessing 5 executive job titles upfront and scraping silent LinkedIn profiles, `signal-watch` aligns signals to **the exact operational pain your product solves first**, collects across **6 public signal sources** (market-wide or scoped to a Book of Business of up to 50 target accounts), filters off-target noise and non-buyer personas deterministically before any LLM call, scores buying intent with Gemini, and backs into each buyer's title, company, and persona fit.

![signal-watch Multi-Source Pain-First Demo](docs/demo.gif)

---

## Key Capabilities

- **6 Pure-Python, MCP-Ready Signal Collectors (`backend/app/sources/`):**
  1. **LinkedIn Posts & Comments (`sources/linkedin.py`):** No-cookie Apify `harvestapi~linkedin-post-search` auto-batched in groups of 5 companies, scraping both posts and comments with parent-post hydration.
  2. **ATS Job Postings (`sources/jobs.py`):** Serper `/search` X-Ray queries across `myworkdayjobs.com`, `greenhouse.io`, `lever.co`, and `icims.com` to surface funded pain (legacy migrations, AI platform builds, governance gaps).
  3. **Executive Triggers, News & Engineering Blogs (`sources/news.py`):** Serper `/news` for CIO/CTO/CDO appointments, M&A, cloud partnerships, and restructuring + `/search` for Medium, Substack, and engineering blogs.
  4. **SEC Filings & Earnings Calls (`sources/sec_edgar.py`):** Free SEC EDGAR API (`10-K`, `10-Q`, `8-K` with CIK resolution, configurable `SEC_USER_AGENT`, and `<= 5 req/sec` fair-access throttling) + Serper earnings transcript highlights.
  5. **Conference Talks & YouTube (`sources/talks.py`):** Serper `/search` for conference speaker abstracts and YouTube tech talks (`person`-scoped).
  6. **GitHub Org Activity (`sources/github.py`):** Free GitHub REST API scanning public org repos and READMEs for AI agent, MCP, and data pipeline experiments.
- **Deterministic Pre-LLM Precision Gates (`pipeline/filter.py`):**
  - Fuzzy target-company enforcement on scoped Book-of-Business scans (drops blank-company and off-target commenters before Gemini).
  - Pitch-aware negative persona filter (drops sales reps, recruiters, HR, and field retail roles before Gemini).
  - URN deduplication, recency cutoff, social/RSVP/thank-you fluff gate, and competing vendor/lead-magnet pitch filter.
- **Strict Comment-Only Scoring & Anti-Cliche Outreach Guard (`pipeline/classifier.py`):**
  - Resilient Gemini caller (`gemini-3.5-flash-lite` with exponential backoff and automatic model failover on `503`/`429`).
  - Scores comments strictly on the commenter's own words (never leaking parent-post score onto throwaway RSVPs).
  - Verifies verbatim `evidence_quote` substrings and strips banned SDR cliches / channel mismatches (e.g., never says `"loved your post"` on a comment).
- **Account Context + Rolled-Up Person Signals UI (`frontend/`):**
  - Groups signals by target account with an **Account Context** banner (Jobs, SEC/Earnings, News & Blogs, GitHub) above contact-rolled-up **Person Signals** with source badges.
  - Structured **Dismiss Reason** dropdown (`Off-target company`, `Generic fluff`, `Wrong persona`, `Bad outreach angle`, `Other`) persisted in SQLite and exported in CSV to build a clean negative-example dataset.
- **Zero-Spend Mock Mode (`mock=true`):** Exercises all 6 signal sources and precision filters end-to-end with zero API keys required.

---

## Quick Start

### 1. Configure Environment (Optional for Mock Mode)
```powershell
Copy-Item .env.example .env
```
- **Mock Mode (`mock=true`):** Works immediately out of the box with **zero API keys**—click **Fill Sample (All 6) → Run Scan (Mock)**.
- **Live Mode (`mock=false`):** Configure keys in `.env` (see [.env.example](./.env.example)):
  - `GEMINI_API_KEY` — Required for Stage 1 query/company resolution and Stage 4 scoring.
  - `APIFY_API_TOKEN` — Required for LinkedIn post/comment search and optional Winner Profile Enrichment.
  - `SERPER_API_KEY` — Optional; enables ATS Job Postings, News & Engineering Blogs, Earnings Transcripts, and Talks & YouTube.
  - `SEC_USER_AGENT` — Free SEC EDGAR Fair Access header (`"AppName ContactEmail"`).
  - `GITHUB_TOKEN` — Optional; raises GitHub REST API rate limit from 60/hr to 5,000/hr.

### 2. Launch Full Stack (`localhost:8000` + `localhost:5173`)
**Windows PowerShell:**
```powershell
.\dev.ps1
```
**macOS / Linux:**
```bash
chmod +x dev.sh && ./dev.sh
```

Then open **http://localhost:5173** (interactive OpenAPI docs at **http://localhost:8000/docs**).

---

## Running Tests & Build Checks

```powershell
# Backend unit, multi-source, DB migration, and regression tests (36 tests)
backend\.venv\Scripts\pytest.exe backend/tests -v

# Frontend TypeScript & Vite production build
npm --prefix frontend run build
```

See [AGENTS.md](./AGENTS.md) for autonomous GTM agent integration (`POST /api/scans?wait=true`, `GET /api/signals`, `PATCH /api/signals/{id}`).
