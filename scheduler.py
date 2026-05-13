"""
Optional long-running scheduler: daily CSV ingest + phase-1 enrichment.

Run: python scheduler.py

Configure DOMAIN_METADATA_CSV_URL and paths in .env (see .env.example).
"""

from __future__ import annotations

import os
import traceback

import sqlite3

from apscheduler.schedulers.blocking import BlockingScheduler

from discovery.cli import main as cli_main
from discovery.config import DEFAULT_DB_PATH


def _safe_run(name: str, fn) -> None:
    try:
        fn()
    except Exception as e:
        print(f"[scheduler] {name} failed: {e}")
        traceback.print_exc()


def _db_domain_count(db_path: str) -> int:
    if not db_path:
        return 0
    if db_path.strip().lower().startswith(("postgres://", "postgresql://")):
        try:
            import psycopg
        except ImportError:
            return 0
        try:
            with psycopg.connect(db_path, autocommit=True) as conn:
                cur = conn.execute("SELECT COUNT(*) AS c FROM domains")
                row = cur.fetchone()
                if isinstance(row, dict):
                    return int(row.get("c") or 0)
                return int(row[0] or 0)
        except Exception:
            return 0

    if not os.path.exists(db_path):
        return 0
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        cur = conn.execute("SELECT COUNT(*) AS cnt FROM domains")
        row = cur.fetchone()
        n = int(row["cnt"] if row else 0)
        conn.close()
        return n
    except Exception:
        # Table might not exist yet; treat as empty.
        return 0


def fetch_and_ingest() -> None:
    # ingest auto-builds the daily .ai DomainMetaData URL when no source is configured
    # default is days-ago=1 (yesterday)
    cli_main(["ingest", "--days-ago", "1"])


def run_phase1() -> None:
    cli_main(["enrich-phase1", "--limit", os.getenv("PHASE1_BATCH", "150")])


def run_phase1_recheck() -> None:
    cli_main(
        [
            "enrich-phase1",
            "--limit",
            os.getenv("PHASE1_RECHECK_BATCH", "200"),
            "--recheck-days",
            os.getenv("PHASE1_RECHECK_DAYS", "5"),
        ]
    )


def run_phase2() -> None:
    cli_main(["enrich-phase2", "--limit", os.getenv("PHASE2_BATCH", "40")])


def run_alerts() -> None:
    cli_main(["alert-digest"])


def _ingest_on_start_enabled() -> bool:
    return os.getenv("DISCOVERY_INGEST_ON_START", "1").lower() in ("1", "true", "yes")


def _ingest_retry_minutes() -> int:
    try:
        return max(0, int(os.getenv("DISCOVERY_INGEST_RETRY_MINUTES", "15")))
    except ValueError:
        return 15


if __name__ == "__main__":
    # Pull DomainMetaData (yesterday .ai list) automatically — no manual CLI.
    # - On every process start: optional ingest (DISCOVERY_INGEST_ON_START, default on).
    # - If DB was empty: phase1 once ingest succeeds; if still empty, retry ingest on an interval.
    # - Daily: ingest 02:00 UTC, phase1 03:30, etc.
    db_path = DEFAULT_DB_PATH
    count_before = _db_domain_count(db_path)
    if _ingest_on_start_enabled() or count_before == 0:
        print(
            "[scheduler] Running automatic ingest (--days-ago 1). "
            "Set DOMAIN_METADATA_COOKIE on Render if downloads return login/HTML."
        )
        _safe_run("startup_ingest", fetch_and_ingest)

    count_after_ingest = _db_domain_count(db_path)
    if count_before == 0 and count_after_ingest > 0:
        print("[scheduler] First domains loaded; running initial phase1.")
        _safe_run("initial_phase1", run_phase1)

    sched = BlockingScheduler(timezone="UTC")
    sched.add_job(fetch_and_ingest, "cron", hour=2, minute=0, id="ingest")
    sched.add_job(run_phase1, "cron", hour=3, minute=30, id="phase1")
    sched.add_job(run_phase1_recheck, "cron", day="*/5", hour=4, minute=15, id="phase1_recheck")
    sched.add_job(run_phase2, "cron", hour=5, minute=0, id="phase2")
    sched.add_job(run_alerts, "cron", hour=8, minute=0, id="alerts")

    retry_every = _ingest_retry_minutes()
    if count_before == 0 and count_after_ingest == 0 and retry_every > 0:

        def _retry_ingest_until_nonempty() -> None:
            if _db_domain_count(db_path) > 0:
                try:
                    sched.remove_job("ingest_retry_until_nonempty")
                except Exception:
                    pass
                return
            print("[scheduler] DB still empty; retrying ingest + phase1.")
            _safe_run("retry_ingest", fetch_and_ingest)
            if _db_domain_count(db_path) > 0:
                _safe_run("retry_phase1", run_phase1)
                try:
                    sched.remove_job("ingest_retry_until_nonempty")
                except Exception:
                    pass

        sched.add_job(
            _retry_ingest_until_nonempty,
            "interval",
            minutes=retry_every,
            id="ingest_retry_until_nonempty",
            coalesce=True,
            max_instances=1,
        )
        print(
            f"[scheduler] Ingest produced no rows yet; will retry every {retry_every}m "
            f"until domains exist (set DOMAIN_METADATA_COOKIE if feed is gated). "
            f"Disable retries: DISCOVERY_INGEST_RETRY_MINUTES=0"
        )

    print(
        "Scheduler started (UTC): ingest(yesterday) 02:00, phase1 03:30, "
        "phase1_recheck_every_5_days 04:15, phase2 05:00, alerts 08:00"
    )
    sched.start()
