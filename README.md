# AI Company Discovery

A pipeline that surfaces newly registered `.ai` domains as early signals for AI startups. Every day it pulls a fresh list of new `.ai` registrations, scrapes each site for product and team signals, scores them for VC relevance, and presents everything in a Streamlit dashboard for human review.

---

## What it does

1. **Ingests** newly registered `.ai` domains — upload a daily ZIP from [DomainMetaData](https://domainmetadata.com/) through the UI, or point the CLI at a local file
2. **Phase 1 — website enrichment**: fetches each domain's homepage, extracts signals, filters spam/parked domains, and scores 0–100
3. **Phase 2 — external enrichment** (optional): LinkedIn, GitHub, Twitter/X, and hiring signals
4. **Streamlit UI**: browse scored domains, review queue, label real/spam/unsure, export labeled CSV
5. **ML model**: trains on your labels to predict which new domains are real startups
6. **Scheduler**: runs Phase 1, Phase 2, and alerts automatically after each ingest

---

## Project layout

```
discovery/              Core pipeline
  cli.py                CLI entry points (ingest, enrich-phase1, enrich-phase2, train-ml, alert-digest)
  config.py             All env var loading
  database.py           SQLite + Postgres connection helpers, schema, migrations
  domain_ingestion.py   Load CSV/ZIP/TXT of domains into the database
  feed_download.py      Download daily .ai ZIP from DomainMetaData (handles auth)
  pipeline_phase1.py    Website fetch → filter → score loop
  website_enricher.py   Homepage fetcher, HTML parser, signal extractor
  landing_validation.py AI keyword detection, content quality scoring, email validation
  filter_junk.py        Spam / parked domain filter
  scorer.py             Phase 1 VC scoring rubric (0–100)
  advanced_scorer.py    Phase 2 multi-signal scoring
  ml_scorer.py          RandomForest model trained on human labels
  enrichment_orchestrator.py  Phase 2 coordinator (LinkedIn, GitHub, Twitter, hiring)
  linkedin_enricher.py  LinkedIn company lookup
  github_enricher.py    GitHub org lookup
  hiring_enricher.py    Hiring / careers page detection
  social_enricher.py    Twitter/X follower lookup
  alerting.py           Email + Slack digest for top new domains
  domain_whois.py       Optional WHOIS lookups

streamlit_app/
  Home.py               Phase 1 dashboard — browse, score, label, upload feed
  pages/2_Intelligence.py  Phase 2 intelligence view
  deploy_gate.py        Optional password gate for deployed UI

scheduler.py            APScheduler wiring for daily jobs
docker/entrypoint.sh    Container startup (Streamlit + scheduler in one process)
Dockerfile              Production image
render.yaml             Render blueprint
data/                   Local SQLite DB, domain downloads, browser profile
tests/                  Unit tests
```

---

## How the pipeline works

### Feed download

`discovery/feed_download.py` handles downloading the daily `.ai` domain list from DomainMetaData. The file is a ZIP containing a CSV/TXT of all domains registered that day. Three authentication modes are supported, tried in order:

1. **Cookie** — paste the `Cookie` header from a successful browser download into `DOMAIN_METADATA_COOKIE`
2. **Username/password** — set `DOMAIN_METADATA_EMAIL` and `DOMAIN_METADATA_PASSWORD`; Playwright logs in and extracts session cookies automatically
3. **Persistent browser session** — set `DOMAIN_METADATA_USE_BROWSER_SESSION=true`; a Chromium window opens on first run, you log in once, and the session is reused for all subsequent automated runs

If none of these are configured, the downloader still tries a plain unauthenticated request (works for free-tier / public endpoints).

### Ingest

`DomainIngestor.ingest_daily_domains()` loads the CSV/TXT into the `domains` table. It normalizes domain strings, strips protocols and trailing dots, and uses `INSERT OR IGNORE` (SQLite) / `ON CONFLICT DO NOTHING` (Postgres) so re-running is always safe. Large `.txt` files (100k+ domains) are streamed in batches of 4000 to avoid memory pressure.

### Phase 1 — website enrichment

`run_phase1_enrichment()` works a batch of domains that have `website_status = NULL` (never processed):

1. **Fetch** — `WebsiteEnricher` hits `https://{domain}` with an 8s timeout, follows redirects, records redirect chain
2. **Parse** — extracts title, meta description, 500-char body excerpt, detects links to `/about`, `/product`, `/contact`, `/careers`, GitHub, LinkedIn, Twitter
3. **Validate** — `landing_validation.py` checks for AI keywords, scores content quality, validates email addresses via DNS MX lookup
4. **Filter** — `SpamFilter` rejects parked domains (GoDaddy, Namecheap parking pages), domains redirecting to registrars, and low-signal pages below a configurable threshold (default: filter score < 40)
5. **Score** — `StartupScorer.score_domain()` produces a 0–100 score from 5 weighted dimensions (see Scoring section)
6. **ML boost** — if an ML model has been trained, `ml_real_prob` adjusts the score up/down by up to ±10 points
7. **Persist** — all signals, score, and rationale are written back to the `domains` row

**Recheck mode**: pass `--recheck-days N` to re-process domains that were dead or had empty content more than N days ago. The scheduler runs this every 5 days to catch sites that went live after initial ingest.

### Spam filter

Before scoring, every domain goes through two checks:

- **Parked domain detection** — matches redirect targets against a list of known parking hosts (GoDaddy, Sedo, Namecheap, etc.) and checks page titles for parked-page language
- **Filter score** — a 0–100 signal score based on HTTP status, title presence, meta description, and body content length. Domains below the threshold (`--threshold`, default 40) are marked `filtered_out` and skipped

### Phase 1 scoring

`StartupScorer` scores each alive domain across 5 dimensions:

| Dimension | Weight | What it looks for |
|-----------|--------|-------------------|
| **Vertical AI fit** | 30% | Industry-specific terms (healthcare, legal, insurance, logistics, compliance), named roles (adjuster, radiologist, paralegal), specific software integrations (Epic, Salesforce, Guidewire) |
| **Commercial viability** | 25% | ROI language, pricing pages, compliance certifications (HIPAA, SOC 2, FedRAMP), spend-heavy verticals |
| **Product maturity** | 20% | About/product/contact page structure, content depth, login/demo/docs/API links, absence of "coming soon" / waitlist-only signals |
| **Founder signals** | 15% | Named founder/team mentions, ex-company signals (ex-Google, ex-OpenAI), school mentions (MIT, Stanford, CMU), LinkedIn/Twitter links |
| **Momentum** | 10% | Customer/testimonial language, hiring pages, private beta / early access, Product Hunt |

The weighted sub-scores are combined and scaled to 0–100. Bonus points for brand-new domains (≤7 days old) and domains with strong AI keyword signals. The final score maps to an action:

- **85+, Low risk** → Reach Out Immediately
- **65–84** → Review
- **45–64** → Monitor
- **<45** → Ignore

### Phase 2 — external enrichment

`EnrichmentOrchestrator` runs on the highest-scored alive domains and pulls:

- **LinkedIn** — company size, founding year, description (requires an approved Partner API token)
- **GitHub** — org public repos, member count, recent commit activity
- **Hiring** — career page detection, Greenhouse/Lever job board scraping, open role count
- **Twitter/X** — handle lookup, follower count (requires `TWITTER_BEARER_TOKEN`)

Phase 2 results are stored in separate joined tables (`domain_linkedin`, `domain_github`, `domain_hiring`, `domain_social`) and feed into `AdvancedStartupScorer` for a richer combined score.

### ML model

Once you have ≥12 human-labeled domains (real/spam), `MLPredictor.train()` fits a `RandomForestClassifier` on the website signals. The model predicts `ml_real_prob` (0–1) for unscored domains. This probability adjusts the phase 1 score:

- `ml_real_prob ≥ 0.7` → score +up to 10 points
- `ml_real_prob ≤ 0.35` → score −up to 10 points

Retrain from the Streamlit sidebar ("Retrain ML model" button) or via `python -m discovery.cli train-ml`.

### Daily scheduler

`scheduler.py` runs an APScheduler blocking loop with these jobs (all UTC):

| Time | Job |
|------|-----|
| 02:00 | Ingest yesterday's `.ai` domains from DomainMetaData |
| 03:30 | Phase 1 enrichment (batch size: `PHASE1_BATCH`, default 150) |
| 04:15 every 5 days | Phase 1 recheck of stalled/dead domains |
| 05:00 | Phase 2 enrichment (batch size: `PHASE2_BATCH`, default 40) |
| 08:00 | Alert digest (email + Slack) |

On startup, the scheduler also runs ingest immediately if the database is empty, and kicks off phase 1 right after if domains were loaded. If ingest fails (e.g. expired cookie), it retries every `DISCOVERY_INGEST_RETRY_MINUTES` minutes (default 15) until rows appear.

---

## Database schema

All data lives in one database (SQLite file locally, Postgres in production). Key tables:

**`domains`** — one row per domain, updated in-place through the pipeline

| Column | Description |
|--------|-------------|
| `domain` | Normalized domain string (unique) |
| `tld` | Top-level domain (always `ai`) |
| `registered_date` | Date from the feed CSV if provided |
| `first_seen_by_us` | UTC timestamp when we ingested it |
| `website_status` | `NULL` (pending) / `alive` / `dead` / `filtered_out` / `parked` |
| `html_title` | Page `<title>` |
| `meta_description` | `<meta name="description">` |
| `text_excerpt` | First 500 chars of body text |
| `has_about_page` | Boolean — detected `/about` link |
| `has_hiring_page` | Boolean — detected careers/jobs link |
| `has_github_link` | Boolean |
| `has_linkedin_link` | Boolean |
| `has_twitter_link` | Boolean |
| `has_email_contact` | Boolean — email found on page |
| `has_mx_valid_email` | Boolean — email domain has MX record |
| `score` | Phase 1 score 0–100 |
| `score_rationale` | Human-readable dimension breakdown |
| `filter_passed` | 1 if passed spam filter, 0 if not |
| `spam_reason` | Reason for filtering if `filter_passed=0` |
| `ai_keyword_score` | AI terminology density score |
| `content_quality_score` | Overall content richness score |
| `ml_real_prob` | ML model probability (real startup) |
| `human_label` | `real` / `spam` / `unsure` (set via UI) |
| `last_enriched` | UTC timestamp of phase 2 enrichment |

**`domain_linkedin`**, **`domain_github`**, **`domain_hiring`**, **`domain_social`** — phase 2 results keyed to `domain_id`.

**`domain_changes`** — audit log of field changes.

The schema is created automatically on first run. Migrations (`ALTER TABLE ADD COLUMN`) are applied on every startup so older databases are updated safely.

---

## Setup (local)

### Requirements

- Python 3.10+
- Optional: Docker (for production deployment)
- Optional: Playwright (`pip install -e ".[browser]" && playwright install chromium`) for JS-heavy sites or browser-session DomainMetaData auth

### Install

```bash
git clone https://github.com/your-org/ai-company-discovery
cd ai-company-discovery

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Mac/Linux:
source .venv/bin/activate

pip install -e ".[dev]"
```

### Configure

```bash
copy .env.example .env   # Windows
cp .env.example .env     # Mac/Linux
```

Edit `.env` — the minimum you need to get started:

```env
# Where to store the database (default is data/startups.db)
STARTUPS_DB_PATH=data/startups.db

# DomainMetaData auth — pick one of these three options:
DOMAIN_METADATA_COOKIE=       # paste Cookie header from browser DevTools
# OR
DOMAIN_METADATA_EMAIL=you@example.com
DOMAIN_METADATA_PASSWORD=yourpassword
# OR
DOMAIN_METADATA_USE_BROWSER_SESSION=true   # opens Chromium on first run
```

Everything else is optional and documented in `.env.example`.

### Run locally

**Option A — upload a ZIP manually through the UI (easiest)**

```bash
streamlit run streamlit_app/Home.py
```

Open [http://localhost:8501](http://localhost:8501), expand "Upload feed", drop your DomainMetaData `.zip` file, set Phase 1 batch size, and click **Run ingest & enrichment**.

**Option B — CLI**

```bash
# Ingest yesterday's .ai domains (auto-downloads from DomainMetaData)
python -m discovery.cli ingest

# Or ingest a local file
python -m discovery.cli ingest path/to/ai-domains-2026-05-08.zip

# Run phase 1 on the 100 most recently ingested domains
python -m discovery.cli enrich-phase1 --limit 100

# Run phase 2 on top-scored alive domains
python -m discovery.cli enrich-phase2 --limit 20

# Open the UI to browse results
streamlit run streamlit_app/Home.py
```

**Option C — full scheduler (runs everything automatically)**

```bash
python scheduler.py
```

The scheduler ingests on startup and then on the daily cron schedule. Leave it running.

---

## Configuration reference

| Variable | Default | Description |
|----------|---------|-------------|
| `STARTUPS_DB_PATH` | `data/startups.db` | SQLite file path |
| `DATABASE_URL` | _(empty)_ | Postgres connection string — overrides `STARTUPS_DB_PATH` when set. Format: `postgresql://user:pass@host:5432/dbname` |
| `DISCOVERY_DATA_DIR` | `data/` | Base directory for downloads and uploads |
| `DOMAIN_METADATA_CSV_URL` | _(empty)_ | Explicit feed URL (auto-built from DomainMetaData if empty) |
| `DOMAIN_METADATA_COOKIE` | _(empty)_ | Full `Cookie` header for authenticated downloads |
| `DOMAIN_METADATA_EMAIL` | _(empty)_ | DomainMetaData login email (Playwright fallback) |
| `DOMAIN_METADATA_PASSWORD` | _(empty)_ | DomainMetaData login password (Playwright fallback) |
| `DOMAIN_METADATA_USE_BROWSER_SESSION` | `false` | Use persistent Chromium profile for downloads |
| `DOMAIN_METADATA_PROFILE_DIR` | `data/domainmetadata_profile` | Path to saved browser profile |
| `INGEST_CSV_PATH` | _(empty)_ | Static local file path for scheduled ingest |
| `STREAMLIT_GATE_PASSWORD` | _(empty)_ | Password to protect the Streamlit UI (leave empty for open access locally) |
| `DISCOVERY_INGEST_ON_START` | `1` | Run ingest when scheduler starts (0 to disable) |
| `DISCOVERY_INGEST_RETRY_MINUTES` | `15` | Retry interval if startup ingest fails; 0 to disable |
| `DISCOVERY_RUN_SCHEDULER` | `1` | Set to `0` to run Streamlit only (no background jobs) |
| `PHASE1_BATCH` | `150` | Phase 1 domains per scheduler run |
| `PHASE2_BATCH` | `40` | Phase 2 domains per scheduler run |
| `PHASE1_RECHECK_BATCH` | `200` | Phase 1 recheck batch size |
| `PHASE1_RECHECK_DAYS` | `5` | Recheck domains stalled longer than this many days |
| `GITHUB_TOKEN` | _(empty)_ | GitHub personal access token for phase 2 org lookup |
| `LINKEDIN_ACCESS_TOKEN` | _(empty)_ | LinkedIn Partner API token for company lookup |
| `TWITTER_BEARER_TOKEN` | _(empty)_ | Twitter/X v2 bearer token for social enrichment |
| `PRODUCT_HUNT_TOKEN` | _(empty)_ | Product Hunt API token |
| `USE_PLAYWRIGHT` | `false` | Use Playwright to render JS-heavy sites in phase 1 |
| `ENABLE_WHOIS_ENRICH` | `false` | Run WHOIS lookup per domain in phase 1 |
| `SMTP_HOST` / `SMTP_PORT` | _(empty)_ / `587` | SMTP settings for alert digest emails |
| `SMTP_USERNAME` / `SMTP_PASSWORD` / `SMTP_SENDER` | _(empty)_ | SMTP credentials |
| `ALERT_RECIPIENTS` | _(empty)_ | Comma-separated emails for daily digest |
| `SLACK_WEBHOOK_URL` | _(empty)_ | Slack incoming webhook for digest notifications |

---

## Streamlit UI

### Home page — Phase 1 dashboard

**Upload feed** (top of page): drop a DomainMetaData `.zip` (or any CSV/TXT with a domain column). Clicking **Run ingest & enrichment** ingests the file and runs Phase 1 on those specific domains in one step. After the run, a summary shows how many were ingested, how many were already in the database, and how many phase 1 updated. A preview table shows the scored results for the uploaded batch.

**Browse all**: shows all scored domains with columns for domain, title, score, six dimension scores (vertical, commercial, maturity, founder, momentum, specificity), website status, human label, and registered date. Filter by:
- Min score slider
- Website status (all / alive / dead / pending)
- Label (Unlabeled / Real / Spam / Unsure)
- Sort by Score or Recently added

**Review queue**: one-at-a-time review mode, ordered by score descending, showing only unlabeled domains. Each card shows the score, title, status, rationale, meta description, and a body text excerpt. Keyboard-friendly: Previous / Next navigation + Real / Unsure / Spam buttons.

**Bulk label mode**: select up to 50 domains and apply one label to all of them at once.

**Details & feedback**: select any domain from the filtered list to see its full signals and give a label. Includes a direct link to open the live site.

**Sidebar**:
- System performance: total labeled, precision by score threshold (real ÷ real+spam at 40/60/75/90)
- Export labeled CSV: download all human-labeled rows
- Retrain ML model: triggers `train-ml` against your current labels

### Intelligence page — Phase 2 view

Aggregates phase 2 enrichment results. Shows companies with LinkedIn data, GitHub activity, hiring signals, and the combined advanced score. Only populated after running `enrich-phase2`.

---

## Deployment on Render

The app runs as a **single Docker container** that starts both Streamlit and the background scheduler together (they share the same SQLite file or Postgres database).

### 1. Build and push the Docker image

```bash
docker build -t YOUR_DOCKERHUB_USERNAME/ai-company-discovery:latest .
docker push YOUR_DOCKERHUB_USERNAME/ai-company-discovery:latest
```

### 2. Create a Render Web Service

1. New → Web Service → **Deploy an existing image from a registry**
2. Image URL: `docker.io/YOUR_DOCKERHUB_USERNAME/ai-company-discovery:latest`
3. Instance type: Starter (or Hobby)
4. Add a **Persistent Disk** (for SQLite): mount path `/data`, size 1 GB

### 3. Set environment variables in Render

**Required (pick one database option):**

| Key | Value |
|-----|-------|
| `DATABASE_URL` | Postgres connection string (recommended for production) |
| `STARTUPS_DB_PATH` | `/data/startups.db` (if using the persistent disk instead) |
| `DISCOVERY_DATA_DIR` | `/data` (required if using SQLite disk) |

**Required for UI security:**

| Key | Value |
|-----|-------|
| `STREAMLIT_GATE_PASSWORD` | A strong password — protects the Streamlit UI |

**Note on feed ingestion**: The production Docker image does not include a browser (Playwright), so the scheduler cannot automatically download the daily ZIP from DomainMetaData on Render. The normal workflow is:

1. Log in to [domainmetadata.com](https://domainmetadata.com/) in your browser
2. Download the daily `.ai` domain ZIP manually
3. Upload it through the Streamlit UI ("Upload feed" section) and click **Run ingest & enrichment**

The scheduler still handles Phase 1 enrichment, Phase 2, and alerts automatically after each ingest.

**Optional — cookie-based automatic download:**

If you set `DOMAIN_METADATA_COOKIE`, the scheduler will attempt to download the feed automatically at 02:00 UTC. Copy the full `Cookie` header from your browser's DevTools Network tab while logged into DomainMetaData and downloading a ZIP. Cookies expire after days to weeks — when the scheduler logs "returned HTML instead of ZIP", paste a fresh cookie into the Render environment variable (no redeploy needed).

| Key | Value |
|-----|-------|
| `DOMAIN_METADATA_COOKIE` | Full `Cookie` header from browser DevTools on a successful `.ai` ZIP download |

**Optional:**

```
GITHUB_TOKEN
LINKEDIN_ACCESS_TOKEN
TWITTER_BEARER_TOKEN
SLACK_WEBHOOK_URL
ALERT_RECIPIENTS
```

### 4. Health check

Set health check path to `/_stcore/health`.

### 5. After deploy

Open the app URL. To load your first batch of domains:
1. Download a daily `.ai` ZIP from [domainmetadata.com](https://domainmetadata.com/)
2. In the Streamlit UI, expand **Upload feed**, drop the ZIP, and click **Run ingest & enrichment**

Phase 1 scoring runs immediately on the uploaded domains. Results appear in the table within a few minutes depending on batch size. From then on, upload a new ZIP whenever you want to load fresh domains.

### Important Render notes

- **One service only**: Streamlit and the scheduler run in the same container so they share the same SQLite file. Do not create two separate Render services for the same SQLite DB — they would get separate disk mounts and diverge.
- **Postgres**: If you use `DATABASE_URL` (Postgres), you do not need the persistent disk. Postgres is the recommended setup for production because it survives container restarts without data loss.
- **Session state resets on redeploy**: Streamlit session state is in-memory. After a redeploy the UI starts fresh — upload your feed again to see results.

---

## CLI reference

```bash
# Ingest from the auto-built DomainMetaData URL (yesterday's .ai domains)
python -m discovery.cli ingest

# Ingest a specific number of days ago
python -m discovery.cli ingest --days-ago 2

# Ingest from a local file (ZIP, CSV, or TXT)
python -m discovery.cli ingest path/to/domains.zip

# Ingest from an explicit URL
python -m discovery.cli ingest --download-url https://domainmetadata.com/download/ai/ai-domains-2026-05-08.zip

# Run phase 1 on up to 200 pending domains
python -m discovery.cli enrich-phase1 --limit 200

# Recheck domains that were dead or empty more than 7 days ago
python -m discovery.cli enrich-phase1 --limit 200 --recheck-days 7

# Run phase 2 on top 30 domains scored >= 50
python -m discovery.cli enrich-phase2 --limit 30 --min-score 50

# Run phase 2 on specific domains
python -m discovery.cli enrich-phase2 example.ai other.ai

# Send alert digest for domains scored >= 75 in the last 24 hours
python -m discovery.cli alert-digest --min-score 75 --hours 24

# Train ML model on current labels
python -m discovery.cli train-ml

# Use a different database
python -m discovery.cli --db /path/to/other.db enrich-phase1 --limit 50
```

---

## Tests

```bash
pytest tests/
```

Tests cover the spam filter logic, pipeline validation, and landing page validation. Run them before any significant change to the scoring or filtering logic.

---

## Troubleshooting

**"DomainMetaData returned HTML instead of ZIP"**
The download cookie is expired or missing. Copy a fresh `Cookie` header from your browser (DevTools → Network tab, find a `.zip` download request) and set `DOMAIN_METADATA_COOKIE` in your environment.

**Upload works but Results table is empty after pipeline**
This was a bug with psycopg3 array parameter handling. Fixed in `fix-query-15` — rebuild and redeploy.

**"AxiosError: Request failed with status code 400" on file upload**
Streamlit's XSRF protection doesn't work behind Render's reverse proxy. Fixed in `fix-cors-13` by adding `--server.enableXsrfProtection false` to the entrypoint — rebuild and redeploy.

**Phase 1 updated 0 domains but there are pending rows**
The domains may have `website_status` already set (previously processed). Use `--recheck-days 5` to reprocess stale rows.

**Scores seem low / nothing reaches "Reach Out Immediately"**
The scorer is intentionally conservative — it's looking for specific industry verticals, named founders, and concrete product signals. Generic "AI platform" copy scores low by design. Review the `score_rationale` column to see which dimensions are weak.

**ML model not improving scores**
The model needs at least 12 labeled rows (a mix of `real` and `spam`) to train. Once you've labeled enough, click "Retrain ML model" in the sidebar or run `python -m discovery.cli train-ml`.
