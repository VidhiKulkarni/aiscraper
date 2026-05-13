# AI company discovery

Pipeline to surface newly registered **.ai** domains, filter noise, fetch lightweight website signals, score candidates (phase 1), then optionally enrich with LinkedIn, hiring ATS hints, social links, and a multi-signal confidence score (phase 2). A Streamlit UI supports triage and feedback.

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

By default, scheduled ingest pulls **yesterday's** `.ai` domains (`--days-ago 1`).
The scheduler also rechecks stalled domains every 5 days via phase 1 (never `alive` rows that already passed filtering and were scored).
You can tune this with:

- `PHASE1_BATCH` (default `150`)
- `PHASE2_BATCH` (default `40`)
- `PHASE1_RECHECK_BATCH` (default `200`)
- `PHASE1_RECHECK_DAYS` (default `5`)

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

## VC Lead Ranking Rubric (Phase 1)

Scoring is designed as an **early signal** of founder quality, company seriousness, and market relevance (not proof of company quality). The goal is to prioritize domains for human review.

### Main dimensions and weights

Phase-1 scoring uses six weighted dimensions:

```text
1. Founder Quality — 30%
2. Product Clarity — 15%
3. Market Attractiveness — 20%
4. Technical Depth — 15%
5. Traction / Legitimacy — 10%
6. Reachability — 10%
```

The scorer outputs:

```text
Overall Score: 0–100
Founder Quality: 0–5
Market Quality: 0–5
Product Clarity: 0–5
Technical Depth: 0–5
Traction / Legitimacy: 0–5
Reachability: 0–5
Risk Flags: Low / Medium / High
Suggested Action: Ignore / Monitor / Review / Reach Out Immediately
```

### What each dimension looks for

**Founder / team signals**
- Named founders/team, plus links to LinkedIn/X/personal pages.
- Background quality (technical/operator/research), ex-company and school hints, founder-market fit.
- Presence of real identity signals is weighted heavily for early-stage domains.

**Product clarity**
- Clear one-liner and specific customer segment.
- Defined workflow pain point and concrete use cases.
- Penalizes vague “future of intelligence” style copy.

**Market attractiveness**
- Priority for painful, high-budget, venture-scale categories (enterprise, healthcare, legal, finance, security, devtools, infra, compliance, etc.).
- Lower confidence for saturated low-budget novelty categories.

**Technical depth / AI differentiation**
- Specific technical evidence (agents/evals/retrieval/fine-tuning/integrations/docs/API/SDK/benchmarking/privacy/deployment).
- Better scores for signs of real implementation and workflow moat vs thin wrappers.

**Traction / legitimacy**
- Signals such as customer language, case studies, testimonials, hiring/careers, pricing/demo flow, policy/legal pages, compliance mentions.
- General website maturity and credibility.

**Founder reachability**
- Contactability via valid email, contact page, LinkedIn/X links, and booking/contact flows.
- This matters because fast outreach is a core workflow goal.

### Automatic upweight signals

These should move domains up in queue priority:

- Founder identity signals + credible technical background.
- Clear product for a specific enterprise workflow.
- Strong market pain with budget owner.
- Technical specificity with implementation evidence (docs/API/integrations).
- Early traction signals (customers/testimonials/hiring/maturity pages).
- Newly registered domains with non-trivial product signal.
- Stealth-adjacent language (`private beta`, `early access`, `request access`) with credible founder cues.

### Red flags and penalties

These lower rank and may increase risk flags:

- No clear product description.
- No human/team identity signals.
- Generic “AI platform” buzzword language only.
- No contact path.
- Waitlist-only with little detail.
- Broken/placeholder site or low-content shell.
- Fake-looking testimonial/team signals.
- Overclaim language (for example “AGI for everything”).

### Example output (per domain)

```text
domain: example.ai
summary: AI agent for automating insurance claim review.
founders: 2 identified; one ex-Stripe ML engineer, one former claims operations lead.
market: insurance automation; large enterprise budget; high pain point.
technical signals: document extraction, workflow integrations, human-in-the-loop review.
traction signals: private beta, 3 customer testimonials, demo booking page.
risk flags: no pricing, no public docs.
score: 86/100
recommendation: Reach out immediately.
reason: Strong founder-market fit, clear enterprise pain point, and credible technical wedge.
```

## Recommended future enrichments

Website-only scoring is useful but incomplete. High-value next steps:

1. Extract names from the site and match to LinkedIn/X/Google Scholar.
2. Detect prior employers, schools, and whether founders are still employed elsewhere.
3. Detect publication/patent signals for technical credibility.
4. Classify company category and compare against saturated segments.
5. Detect stealth-like language patterns and timing signals.
6. Generate a suggested outreach angle for top-ranked domains.
