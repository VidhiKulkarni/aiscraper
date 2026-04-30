"""
Optional long-running scheduler: daily CSV ingest + phase-1 enrichment.

Run: python scheduler.py

Configure DOMAIN_METADATA_CSV_URL and paths in .env (see .env.example).
"""

from __future__ import annotations

import os
from datetime import datetime

from apscheduler.schedulers.blocking import BlockingScheduler

from discovery.cli import main as cli_main


def fetch_and_ingest() -> None:
    # ingest auto-builds the daily .ai DomainMetaData URL when no source is configured
    cli_main(["ingest"])


def run_phase1() -> None:
    cli_main(["enrich-phase1", "--limit", os.getenv("PHASE1_BATCH", "150")])


def run_phase2() -> None:
    cli_main(["enrich-phase2", "--limit", os.getenv("PHASE2_BATCH", "40")])


def run_alerts() -> None:
    cli_main(["alert-digest"])


if __name__ == "__main__":
    sched = BlockingScheduler(timezone="UTC")
    sched.add_job(fetch_and_ingest, "cron", hour=2, minute=0, id="ingest")
    sched.add_job(run_phase1, "cron", hour=3, minute=30, id="phase1")
    sched.add_job(run_phase2, "cron", hour=5, minute=0, id="phase2")
    sched.add_job(run_alerts, "cron", hour=8, minute=0, id="alerts")
    print("Scheduler started (UTC): ingest 02:00, phase1 03:30, phase2 05:00, alerts 08:00")
    sched.start()
