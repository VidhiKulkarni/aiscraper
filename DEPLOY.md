# Deploy on Render (Hobby) + Docker Hub

This app needs **one** long-lived service that runs **both**:

- **Streamlit** (web UI) on Render’s `PORT`
- **`scheduler.py`** (daily yesterday ingest, phase1, phase2, alerts, 5-day recheck)

They must share **one SQLite file**, so use **one Docker container** with the provided `Dockerfile` (not two separate Render services pointing at different disks).

## 1. Build and push to Docker Hub

From the repo root (after logging in: `docker login`):

```bash
docker build -t YOUR_ORG/ai-company-discovery:latest .
docker push YOUR_ORG/ai-company-discovery:latest
```

Replace `YOUR_ORG` with your private org on Docker Hub.

## 2. Render — Web Service from registry

1. **New** → **Web Service** → **Deploy an existing image from a registry**.
2. Image URL: `docker.io/YOUR_ORG/ai-company-discovery:latest` (add registry credentials if the repo is private).
3. **Instance type**: Hobby (or Starter as available).
4. **Add a persistent disk** (recommended):
   - Mount path: `/data`
   - Size: 1 GB is enough to start.

5. **Environment variables** (minimum):

   | Key | Value |
   |-----|--------|
   | `DATABASE_URL` | Prisma Postgres connection string (preferred) |
   | `STARTUPS_DB_PATH` | `/data/startups.db` (only if using SQLite) |
   | `DISCOVERY_DATA_DIR` | `/data` (only if using SQLite downloads/disk) |

   Optional **password before the Streamlit UI** (same password for all users):

   | Key | Value |
   |-----|--------|
   | `STREAMLIT_GATE_PASSWORD` | choose a strong secret (set only in Render / `.env`, never commit) |

   If this variable is **unset**, the app stays open (typical for local dev). Set it **after** deploy in the service **Environment** tab.

   Optional for DomainMetaData login-gated feeds:

   - `DOMAIN_METADATA_COOKIE` — full `Cookie` header from your browser session.

   Optional phase-2 APIs:

   - `LINKEDIN_ACCESS_TOKEN`, `TWITTER_BEARER_TOKEN`, etc.

6. **Health check** (optional): path `/_stcore/health` on the service URL.

The container entrypoint starts Streamlit in the background and runs the scheduler in the foreground so daily jobs run automatically (UTC times in `scheduler.py`).

## 3. Scheduler times (UTC)

See `scheduler.py`:

- `02:00` — ingest **yesterday’s** `.ai` list (`ingest --days-ago 1`)
- `03:30` — phase 1 enrichment
- `04:15` — every **5 days** — recheck (dead / filtered_out / empty excerpt)
- `05:00` — phase 2
- `08:00` — alert digest

Tune batch sizes with `PHASE1_BATCH`, `PHASE2_BATCH`, `PHASE1_RECHECK_BATCH`, `PHASE1_RECHECK_DAYS`.

## 4. UI-only mode (no scheduler)

Set:

```text
DISCOVERY_RUN_SCHEDULER=0
```

Useful for a one-off UI test; **do not use in production** if you want automatic ingest.

## 5. Notes

- **SQLite + Render**: attach the disk only to this **one** service so the DB path stays consistent.
- If you later split Streamlit and worker into **two** services, you need a **network database** (e.g. Postgres) — SQLite cannot be shared safely across two machines.
