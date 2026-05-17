"""Load daily .ai domain CSV exports into SQLite."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from discovery.config import DEFAULT_DB_PATH
from discovery.database import db_session, init_db, migrate_domains_columns


def _normalize_domain(raw: str) -> str:
    s = str(raw).lower().strip()
    if "://" in s:
        s = s.split("://", 1)[-1].split("/")[0]
    return s.rstrip(".")


def _load_domain_table(path: Path) -> pd.DataFrame:
    """CSV/TSV from providers, or plain .txt with one domain per line."""
    suf = path.suffix.lower()
    if suf == ".txt":
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
        domains: list[str] = []
        for line in raw:
            d = _normalize_domain(line.split("#", 1)[0].split(",", 1)[0])
            if d and "." in d:
                domains.append(d)
        return pd.DataFrame({"domain": domains})
    if suf == ".tsv":
        return pd.read_csv(path, sep="\t")
    return pd.read_csv(path)


def _pick_column(df: pd.DataFrame, candidates: list[str]) -> str | None:
    lower = {c.lower().strip(): c for c in df.columns}
    for cand in candidates:
        if cand.lower() in lower:
            return lower[cand.lower()]
    return None


def extract_domains_from_source(path: str | Path) -> list[str]:
    """Return unique normalized domains from a CSV/TSV/TXT or ZIP containing one."""
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"CSV or ZIP not found: {source}")
    if source.suffix.lower() == ".zip":
        from discovery.feed_download import extract_zip_to_csv

        source = extract_zip_to_csv(source)

    if source.suffix.lower() == ".txt":
        raw = source.read_text(encoding="utf-8", errors="replace").splitlines()
        seen: set[str] = set()
        out: list[str] = []
        for line in raw:
            d = _normalize_domain(line.split("#", 1)[0].split(",", 1)[0])
            if d and "." in d and d not in seen:
                seen.add(d)
                out.append(d)
        return out

    df = _load_domain_table(source)
    if df.empty:
        return []
    dom_col = _pick_column(
        df,
        ["domain", "domain_name", "name", "hostname", "url", "website", "host", "site"],
    )
    if not dom_col:
        raise ValueError(f"CSV must include a domain column; got columns: {list(df.columns)}")

    seen: set[str] = set()
    out: list[str] = []
    for raw in df[dom_col].tolist():
        d = _normalize_domain(raw)
        if d and "." in d and d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _is_postgres_conn(conn: Any) -> bool:
    return conn.__class__.__module__.startswith("psycopg")


def _insert_sql(conn: Any) -> str:
    if _is_postgres_conn(conn):
        return """
        INSERT INTO domains (domain, tld, registered_date, first_seen_by_us)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (domain) DO NOTHING
        """
    return """
    INSERT OR IGNORE INTO domains (domain, tld, registered_date, first_seen_by_us)
    VALUES (?, ?, ?, ?)
    """


def _insert_batch(conn: Any, batch: list[tuple[str, str, str | None, str]]) -> int:
    if not batch:
        return 0
    with conn.cursor() as cur:
        cur.executemany(_insert_sql(conn), batch)
        rowcount = getattr(cur, "rowcount", 0) or 0
    return max(0, int(rowcount))


def _ingest_txt_streaming(conn: Any, path: Path, now_iso: str, batch_size: int = 4000) -> int:
    """Line-by-line .txt ingest — avoids loading ~1M rows into pandas + slow iterrows()."""
    batch: list[tuple[str, str, str | None, str]] = []
    new_count = 0
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            d = _normalize_domain(line.split("#", 1)[0].split(",", 1)[0])
            if not d or "." not in d:
                continue
            tld = d.rsplit(".", 1)[-1]
            batch.append((d, tld, None, now_iso))
            if len(batch) >= batch_size:
                new_count += _insert_batch(conn, batch)
                batch.clear()
    if batch:
        new_count += _insert_batch(conn, batch)
    return new_count


class DomainIngestor:
    def __init__(self, db_path: str = DEFAULT_DB_PATH):
        self.db_path = db_path

    def ingest_daily_domains(self, csv_path: str | Path) -> int:
        path = Path(csv_path)
        if not path.exists():
            raise FileNotFoundError(f"CSV or ZIP not found: {path}")
        if path.suffix.lower() == ".zip":
            from discovery.feed_download import extract_zip_to_csv

            path = extract_zip_to_csv(path)

        now_iso = datetime.utcnow().isoformat(timespec="seconds") + "Z"
        display_name = path.name

        with db_session(self.db_path) as conn:
            init_db(conn)
            migrate_domains_columns(conn)

            if path.suffix.lower() == ".txt":
                new_count = _ingest_txt_streaming(conn, path, now_iso)
                conn.commit()
                print(f"Ingested {new_count} new domains from {display_name}")
                return new_count

            df = _load_domain_table(path)
            if df.empty:
                return 0

            dom_col = _pick_column(
                df,
                ["domain", "domain_name", "name", "hostname", "url", "website", "host", "site"],
            )
            if not dom_col:
                raise ValueError(
                    f"CSV must include a domain column; got columns: {list(df.columns)}"
                )

            reg_col = _pick_column(
                df,
                [
                    "registration_date",
                    "registered_date",
                    "created_date",
                    "registered",
                    "date",
                ],
            )

            new_count = 0
            batch: list[tuple[str, str, str | None, str]] = []
            batch_size = 4000
            for _, row in df.iterrows():
                domain = _normalize_domain(row[dom_col])
                if not domain or "." not in domain:
                    continue
                tld = domain.rsplit(".", 1)[-1] if "." in domain else "ai"
                reg_val: Any = None
                if reg_col and reg_col in row.index and pd.notna(row[reg_col]):
                    reg_val = str(row[reg_col])
                batch.append((domain, tld, reg_val, now_iso))
                if len(batch) >= batch_size:
                    new_count += _insert_batch(conn, batch)
                    batch.clear()
            if batch:
                new_count += _insert_batch(conn, batch)
            conn.commit()

        print(f"Ingested {new_count} new domains from {display_name}")
        return new_count


if __name__ == "__main__":
    import sys

    p = sys.argv[1] if len(sys.argv) > 1 else "today_ai_domains.csv"
    ingestor = DomainIngestor()
    ingestor.ingest_daily_domains(p)
