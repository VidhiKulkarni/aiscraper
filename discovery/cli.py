"""Command-line entry points for ingest, phase-1 pipeline, and phase-2 enrichment."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

from discovery.config import (
    DEFAULT_DB_PATH,
    DOMAIN_METADATA_COOKIE,
    DOMAIN_METADATA_CSV_URL,
    INGEST_CSV_PATH,
)
from discovery.domain_ingestion import DomainIngestor
from discovery.enrichment_orchestrator import EnrichmentOrchestrator
from discovery.feed_download import download_url_to_csv
from discovery.pipeline_phase1 import run_phase1_enrichment


def _build_domainmetadata_daily_url(tld: str = "ai", days_ago: int = 1) -> str:
    dt = (datetime.now(timezone.utc) - timedelta(days=max(0, days_ago))).date()
    tld = (tld or "ai").strip().lower()
    return f"https://domainmetadata.com/download/{tld}/{tld}-domains-{dt.isoformat()}.zip"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="AI Startup Discovery pipeline")
    p.add_argument("--db", default=DEFAULT_DB_PATH, help="SQLite database path")
    sub = p.add_subparsers(dest="cmd", required=True)

    ingest = sub.add_parser("ingest", help="Load domains from CSV")
    ingest.add_argument("csv", nargs="?", default=None, help="Path to CSV file")
    ingest.add_argument(
        "--download-url",
        default=None,
        help="Download feed from URL (CSV or ZIP, e.g. DomainMetaData .zip)",
    )
    ingest.add_argument(
        "--cookie",
        default=None,
        help="Optional Cookie header for authenticated feed downloads",
    )
    ingest.add_argument(
        "--auto-tld",
        default="ai",
        help="Auto-build DomainMetaData daily ZIP URL for this TLD when no csv/url is provided (default: ai)",
    )
    ingest.add_argument(
        "--days-ago",
        type=int,
        default=1,
        help="When auto-building URL, use domains from N days ago (default: 1 = yesterday)",
    )

    p1 = sub.add_parser("enrich-phase1", help="Fetch websites, filter, score (phase 1)")
    p1.add_argument("--limit", type=int, default=100)
    p1.add_argument("--threshold", type=int, default=40, help="Min filter score to keep")
    p1.add_argument(
        "--recheck-days",
        type=int,
        default=None,
        help="Recheck domains with empty/dead websites last updated at least N days ago",
    )

    p2 = sub.add_parser("enrich-phase2", help="External signals + advanced score")
    p2.add_argument("--limit", type=int, default=50)
    p2.add_argument("--min-score", type=int, default=40, help="Min phase-1 score to include")
    p2.add_argument(
        "domains",
        nargs="*",
        help="Optional explicit domains; otherwise picks from DB",
    )

    alert = sub.add_parser("alert-digest", help="Send digest for recent high scores")
    alert.add_argument("--min-score", type=int, default=75)
    alert.add_argument("--hours", type=int, default=24)

    train = sub.add_parser("train-ml", help="Train RandomForest on human_label real/spam rows")
    train.add_argument("--min-samples", type=int, default=12)

    args = p.parse_args(argv)

    if args.cmd == "ingest":
        url = args.download_url or DOMAIN_METADATA_CSV_URL
        csv_path = args.csv or INGEST_CSV_PATH
        if not url and not csv_path:
            url = _build_domainmetadata_daily_url(tld=args.auto_tld, days_ago=args.days_ago)
            print(f"Auto-selected download URL: {url}")
        if url and not csv_path:
            csv_path = str(download_url_to_csv(url, cookie_header=(args.cookie or DOMAIN_METADATA_COOKIE)))
        if not csv_path:
            print("Provide a CSV path or set DOMAIN_METADATA_CSV_URL / INGEST_CSV_PATH", file=sys.stderr)
            return 2
        DomainIngestor(args.db).ingest_daily_domains(csv_path)
        return 0

    if args.cmd == "enrich-phase1":
        n = run_phase1_enrichment(
            args.db,
            limit=args.limit,
            filter_score_threshold=args.threshold,
            recheck_after_days=args.recheck_days,
        )
        print(f"Updated {n} domains")
        return 0

    if args.cmd == "enrich-phase2":
        orch = EnrichmentOrchestrator(db_path=args.db)
        if args.domains:
            n = orch.batch_enrich([d.strip().lower() for d in args.domains if d.strip()])
        else:
            n = orch.enrich_new_domains_batch(limit=args.limit, min_phase1_score=args.min_score)
        print(f"Phase-2 enrichment processed {n} domain(s)")
        return 0

    if args.cmd == "alert-digest":
        from discovery.alerting import AlertManager

        sent = AlertManager(db_path=args.db).send_daily_digest(
            min_score=args.min_score, hours=args.hours
        )
        print("Digest sent." if sent else "Nothing to send.")
        return 0

    if args.cmd == "train-ml":
        from discovery.ml_scorer import MLPredictor

        r = MLPredictor(db_path=args.db).train()
        if r.get("ok"):
            print(f"Trained on {r['samples']} rows → {r['path']}")
        else:
            print(r.get("error", "failed"), file=sys.stderr)
            return 2
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
