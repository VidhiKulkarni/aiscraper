import os
from pathlib import Path
from urllib.parse import urlparse

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    # venv missing python-dotenv — env vars still work; run: pip install -e ".[dev]"
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DEFAULT_DB_PATH = DATABASE_URL or os.getenv("STARTUPS_DB_PATH", str(PROJECT_ROOT / "data" / "startups.db"))
DATA_DIR = Path(os.getenv("DISCOVERY_DATA_DIR", str(PROJECT_ROOT / "data")))
DOMAIN_METADATA_CSV_URL = os.getenv("DOMAIN_METADATA_CSV_URL", "")
DOMAIN_METADATA_COOKIE = os.getenv("DOMAIN_METADATA_COOKIE", "")
DOMAIN_METADATA_EMAIL = os.getenv("DOMAIN_METADATA_EMAIL", "")
DOMAIN_METADATA_PASSWORD = os.getenv("DOMAIN_METADATA_PASSWORD", "")
DOMAIN_METADATA_USE_BROWSER_SESSION = os.getenv("DOMAIN_METADATA_USE_BROWSER_SESSION", "").lower() in (
    "1",
    "true",
    "yes",
)
DOMAIN_METADATA_PROFILE_DIR = os.getenv(
    "DOMAIN_METADATA_PROFILE_DIR", str(PROJECT_ROOT / "data" / "domainmetadata_profile")
)
INGEST_CSV_PATH = os.getenv("INGEST_CSV_PATH", "")

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
LINKEDIN_ACCESS_TOKEN = os.getenv("LINKEDIN_ACCESS_TOKEN", "")
TWITTER_BEARER_TOKEN = os.getenv("TWITTER_BEARER_TOKEN", "")

SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USERNAME = os.getenv("SMTP_USERNAME", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_SENDER = os.getenv("SMTP_SENDER", "")
ALERT_RECIPIENTS = [e.strip() for e in os.getenv("ALERT_RECIPIENTS", "").split(",") if e.strip()]

SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")

PRODUCT_HUNT_TOKEN = os.getenv("PRODUCT_HUNT_TOKEN", "")
USE_PLAYWRIGHT = os.getenv("USE_PLAYWRIGHT", "").lower() in ("1", "true", "yes")
ENABLE_WHOIS_ENRICH = os.getenv("ENABLE_WHOIS_ENRICH", "").lower() in ("1", "true", "yes")
PARKED_HOSTS_FILE = os.getenv("PARKED_HOSTS_FILE", "")


def is_network_database_url(path: str) -> bool:
    """True for Postgres-style URLs (never show full string in Streamlit)."""
    return path.strip().lower().startswith(("postgres://", "postgresql://"))


def describe_database_for_ui(path: str) -> str:
    """Host/db summary only — safe for sidebar (no password)."""
    if not path.strip():
        return "(not configured)"
    if not is_network_database_url(path):
        return path
    try:
        u = urlparse(path)
        host = u.hostname or "?"
        port = f":{u.port}" if u.port else ""
        name = (u.path or "").strip("/") or "postgres"
        return f"PostgreSQL @ {host}{port}/{name} (credentials in environment)"
    except Exception:
        return "PostgreSQL (connection details hidden)"
