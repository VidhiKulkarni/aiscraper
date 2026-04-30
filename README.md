# AI company discovery

Pipeline to surface newly registered **.ai** domains, filter noise, fetch lightweight website signals, score candidates (phase 1), then optionally enrich with GitHub, hiring ATS hints, social links, and a multi-signal confidence score (phase 2). A Streamlit UI supports triage and feedback.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
copy .env.example .env
```

## Quick start

```bash
python -m discovery.cli ingest data/sample_domains.csv
python -m discovery.cli enrich-phase1 --limit 20
python -m discovery.cli enrich-phase2 --limit 5
streamlit run streamlit_app/Home.py
```

Open the **Intelligence** page in the sidebar for phase-2 aggregates (after `enrich-phase2`).

## Configuration

| Variable | Purpose |
|----------|---------|
| `STARTUPS_DB_PATH` | SQLite file (default `data/startups.db`) |
| `DOMAIN_METADATA_CSV_URL` | Optional URL to download a daily CSV before ingest |
| `DOMAIN_METADATA_COOKIE` | Optional Cookie header for login-protected feed download |
| `DOMAIN_METADATA_EMAIL` / `DOMAIN_METADATA_PASSWORD` | Optional login credentials fallback for DomainMetaData downloads (uses Playwright) |
| `DOMAIN_METADATA_USE_BROWSER_SESSION` | Use persistent Playwright browser profile for DomainMetaData gated downloads |
| `DOMAIN_METADATA_PROFILE_DIR` | Directory for persisted browser profile/session state |
| `INGEST_CSV_PATH` | Optional default CSV path for scheduled ingest |
| `GITHUB_TOKEN` | Raises GitHub API rate limits for phase 2 |
| `LINKEDIN_ACCESS_TOKEN` | Partner API token if you have org lookup access |
| `TWITTER_BEARER_TOKEN` | Twitter/X v2 for handle lookup |
| `SMTP_*`, `ALERT_RECIPIENTS` | Email digest (`discovery alert-digest`) |
| `SLACK_WEBHOOK_URL` | Optional Slack notification |

## Scheduler (optional)

Long-running UTC jobs (ingest → phase 1 → phase 2 → alerts):

```bash
python scheduler.py
```

Set `DOMAIN_METADATA_CSV_URL` or `INGEST_CSV_PATH` so the 02:00 ingest job has a source.

## Project layout

- `discovery/` — ingest, filters, scraping, scoring, phase-2 enrichers, orchestrator, alerting, CLI
- `streamlit_app/` — Phase 1 `Home.py` and Phase 2 `pages/2_Intelligence.py`
- `scheduler.py` — APScheduler wiring
- `tests/` — basic filter tests

## DomainMetaData (.ai lists)

[DomainMetaData](https://domainmetadata.com/) publishes `.ai` (and other TLD) lists as **ZIP files containing CSV**. From their [internet domain list](https://domainmetadata.com/internet-domain-list), the `.ai` endpoints follow this pattern:

| List | Example URL pattern |
|------|---------------------|
| All known `.ai` | `https://domainmetadata.com/download/ai/ai-domains-all.zip` |
| Active `.ai` | `https://domainmetadata.com/download/ai/ai-domains-active.zip` |
| New (yesterday) | `https://domainmetadata.com/download/ai/ai-domains-YYYY-MM-DD.zip` |
| New (today, may change) | `https://domainmetadata.com/download/ai/ai-domains-YYYY-MM-DD.zip` |

Point `DOMAIN_METADATA_CSV_URL` at one of these, or download a ZIP manually and run:

`python -m discovery.cli ingest path\to\ai-domains-2026-04-04.zip`

The CLI unpacks the ZIP and ingests the largest CSV inside. Large or paid tiers may require a logged-in session; follow their [pricing](https://domainmetadata.com/) / terms.

If your feed URL is login-protected, set `DOMAIN_METADATA_COOKIE` from your browser session (entire `Cookie` header), then run `python -m discovery.cli ingest` or `python scheduler.py`.
As a fallback, you can set `DOMAIN_METADATA_EMAIL` and `DOMAIN_METADATA_PASSWORD`; the downloader will use Playwright login to obtain session cookies automatically.
If the site still serves HTML (anti-bot/gated path), set `DOMAIN_METADATA_USE_BROWSER_SESSION=true`; on first run a browser opens for one-time login, then the saved profile is reused for daily automation.

If neither `DOMAIN_METADATA_CSV_URL` nor `INGEST_CSV_PATH` is set, `python -m discovery.cli ingest` now auto-builds the daily DomainMetaData URL for `.ai` (yesterday by default), downloads it, and ingests it. You can override with:

- `python -m discovery.cli ingest --days-ago 0` (today)
- `python -m discovery.cli ingest --auto-tld ai --days-ago 2` (two days ago)

## Notes

- Update the **date** in “new domains” URLs each day, or use **all** / **active** zips if your plan allows.
- LinkedIn’s public APIs are restricted; the LinkedIn enricher returns empty results without an approved token.
- Respect robots, rate limits, and terms of third-party sites when running enrichment at scale.
