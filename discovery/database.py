"""SQLite schema and connection helpers."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Generator

from discovery.config import DEFAULT_DB_PATH


def ensure_parent_dir(db_path: str) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)


def configure_sqlite_connection(conn: sqlite3.Connection) -> None:
    """WAL + wait on lock — avoids 'database is locked' when Streamlit and CLI share the file."""
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=60000")
    conn.execute("PRAGMA synchronous=NORMAL")


def get_connection(db_path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    ensure_parent_dir(db_path)
    conn = sqlite3.connect(db_path, timeout=60.0)
    conn.row_factory = sqlite3.Row
    configure_sqlite_connection(conn)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS domains (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain TEXT NOT NULL UNIQUE,
            tld TEXT DEFAULT 'ai',
            registered_date TEXT,
            first_seen_by_us TEXT,
            website_status TEXT,
            html_title TEXT,
            meta_description TEXT,
            text_excerpt TEXT,
            has_about_page INTEGER DEFAULT 0,
            has_hiring_page INTEGER DEFAULT 0,
            has_github_link INTEGER DEFAULT 0,
            has_email_contact INTEGER DEFAULT 0,
            raw_html TEXT,
            filter_passed INTEGER,
            spam_reason TEXT,
            score INTEGER,
            score_rationale TEXT,
            score_overall INTEGER,
            score_breakdown TEXT,
            category TEXT,
            last_enriched TEXT,
            human_label TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS domain_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain_id INTEGER NOT NULL,
            field_name TEXT NOT NULL,
            old_value TEXT,
            new_value TEXT,
            changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(domain_id) REFERENCES domains(id)
        );

        CREATE TABLE IF NOT EXISTS domain_linkedin (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain_id INTEGER NOT NULL UNIQUE,
            company_name TEXT,
            linkedin_url TEXT,
            founded_year INTEGER,
            employee_count INTEGER,
            description TEXT,
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(domain_id) REFERENCES domains(id)
        );

        CREATE TABLE IF NOT EXISTS domain_github (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain_id INTEGER NOT NULL UNIQUE,
            org_found INTEGER DEFAULT 0,
            org_name TEXT,
            org_url TEXT,
            public_repos INTEGER,
            org_members INTEGER,
            top_repos TEXT,
            founder_accounts TEXT,
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(domain_id) REFERENCES domains(id)
        );

        CREATE TABLE IF NOT EXISTS domain_hiring (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain_id INTEGER NOT NULL UNIQUE,
            is_hiring INTEGER DEFAULT 0,
            hiring_platform TEXT,
            careers_url TEXT,
            job_count INTEGER DEFAULT 0,
            jobs TEXT,
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(domain_id) REFERENCES domains(id)
        );

        CREATE TABLE IF NOT EXISTS domain_social (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain_id INTEGER NOT NULL UNIQUE,
            twitter_handle TEXT,
            twitter_followers INTEGER,
            twitter_verified INTEGER DEFAULT 0,
            recent_tweets TEXT,
            product_hunt_found INTEGER DEFAULT 0,
            product_hunt_votes INTEGER DEFAULT 0,
            social_links TEXT,
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(domain_id) REFERENCES domains(id)
        );

        CREATE INDEX IF NOT EXISTS idx_domains_website_status ON domains(website_status);
        CREATE INDEX IF NOT EXISTS idx_domains_score_overall ON domains(score_overall);
        CREATE INDEX IF NOT EXISTS idx_domains_created ON domains(created_at);
        """
    )
    conn.commit()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    cur = conn.execute(f"PRAGMA table_info({table})")
    return {row[1] for row in cur.fetchall()}


def migrate_domains_columns(conn: sqlite3.Connection) -> None:
    """Add any missing columns on older DBs (SQLite ADD COLUMN)."""
    cols = _columns(conn, "domains")
    additions: list[tuple[str, str]] = []
    for name, ddl in [
        ("text_excerpt", "TEXT"),
        ("filter_passed", "INTEGER"),
        ("spam_reason", "TEXT"),
        ("score", "INTEGER"),
        ("score_rationale", "TEXT"),
        ("score_overall", "INTEGER"),
        ("score_breakdown", "TEXT"),
        ("category", "TEXT"),
        ("last_enriched", "TEXT"),
        ("human_label", "TEXT"),
        ("ai_keyword_score", "INTEGER"),
        ("ai_keywords_json", "TEXT"),
        ("content_quality_score", "INTEGER"),
        ("email_validation_json", "TEXT"),
        ("redirect_chain_json", "TEXT"),
        ("has_mx_valid_email", "INTEGER"),
        ("js_rendered", "INTEGER"),
        ("whois_json", "TEXT"),
        ("domain_age_days", "INTEGER"),
        ("ml_real_prob", "REAL"),
    ]:
        if name not in cols:
            additions.append((name, ddl))
    for name, ddl in additions:
        conn.execute(f"ALTER TABLE domains ADD COLUMN {name} {ddl}")
    if additions:
        conn.commit()


def migrate_domain_github_columns(conn: sqlite3.Connection) -> None:
    cols = _columns(conn, "domain_github")
    for name, ddl in [
        ("org_activity_json", "TEXT"),
        ("last_commit_days_ago", "INTEGER"),
        ("has_active_development", "INTEGER"),
    ]:
        if name not in cols:
            conn.execute(f"ALTER TABLE domain_github ADD COLUMN {name} {ddl}")
    conn.commit()


@contextmanager
def db_session(db_path: str = DEFAULT_DB_PATH) -> Generator[sqlite3.Connection, None, None]:
    conn = get_connection(db_path)
    init_db(conn)
    migrate_domains_columns(conn)
    migrate_domain_github_columns(conn)
    try:
        yield conn
    finally:
        conn.close()


def domain_id_for(conn: sqlite3.Connection, domain: str) -> int | None:
    row = conn.execute("SELECT id FROM domains WHERE domain = ?", (domain.lower().strip(),)).fetchone()
    return int(row["id"]) if row else None


def log_change(conn: sqlite3.Connection, domain_id: int, field: str, old: Any, new: Any) -> None:
    conn.execute(
        """
        INSERT INTO domain_changes (domain_id, field_name, old_value, new_value)
        VALUES (?, ?, ?, ?)
        """,
        (domain_id, field, None if old is None else str(old), None if new is None else str(new)),
    )


def json_dumps_safe(obj: Any) -> str | None:
    if obj is None:
        return None
    try:
        return json.dumps(obj)
    except (TypeError, ValueError):
        return json.dumps(str(obj))


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {k: row[k] for k in row.keys()}
