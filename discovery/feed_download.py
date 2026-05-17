"""Download DomainMetaData (and similar) ZIP/CSV feeds and resolve to a single CSV path."""

from __future__ import annotations

import csv
import re
import zipfile
import time
from pathlib import Path
from urllib.parse import urlparse

import importlib.util

import requests

from discovery.config import (
    DATA_DIR,
    DOMAIN_METADATA_EMAIL,
    DOMAIN_METADATA_PASSWORD,
    DOMAIN_METADATA_PROFILE_DIR,
    DOMAIN_METADATA_USE_BROWSER_SESSION,
)


def _playwright_installed() -> bool:
    return importlib.util.find_spec("playwright") is not None


def _is_zip_bytes(data: bytes) -> bool:
    return len(data) >= 4 and data[:4] == b"PK\x03\x04"


def _is_html_bytes(data: bytes) -> bool:
    sample = data[:8000].lower()
    if b"<html" in sample or b"<!doctype" in sample or b"<body" in sample:
        return True
    return False


def _is_csv_text(data: bytes) -> bool:
    sample = data[:4096]
    if b"\x00" in sample:
        return False
    if _is_html_bytes(sample):
        return False
    # Heuristic: plain-text CSV often contains commas/newlines quickly.
    return (b"," in sample and b"\n" in sample) or b";" in sample


def _cookie_header_from_playwright_login(email: str, password: str) -> str:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise RuntimeError(
            "Playwright is required for username/password login. Install with: pip install -e \".[browser]\""
        ) from e

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        page.goto("https://domainmetadata.com/login", wait_until="domcontentloaded", timeout=90000)
        page.locator("input[type='email'], input[name='email'], input[type='text']").first.fill(email)
        page.locator("input[type='password'], input[name='password'], input[id*='password']").first.fill(
            password
        )
        page.locator("button[type='submit'], button:has-text('Login'), button:has-text('Sign In')").first.click()
        page.wait_for_load_state("domcontentloaded", timeout=90000)

        cookies = context.cookies("https://domainmetadata.com")
        browser.close()

    pairs = [f"{c['name']}={c['value']}" for c in cookies if c.get("name")]
    if not pairs:
        raise RuntimeError("Login succeeded but no session cookies were captured.")
    return "; ".join(pairs)


def _download_via_persistent_browser_session(url: str) -> bytes:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise RuntimeError(
            "Playwright is required for browser-session download. Install with: pip install -e \".[browser]\""
        ) from e

    profile_dir = Path(DOMAIN_METADATA_PROFILE_DIR).expanduser().resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=False,
            accept_downloads=True,
        )
        page = context.new_page()
        page.goto("https://domainmetadata.com/login", wait_until="domcontentloaded", timeout=120000)
        print(
            "Browser session opened for DomainMetaData. If redirected to signup/login, "
            "complete login in the browser window; retry will happen automatically."
        )
        # Let user complete manual login if needed.
        deadline = time.time() + 300
        while time.time() < deadline:
            page_url = page.url.lower()
            on_auth_page = ("signup" in page_url) or ("login" in page_url)
            cookies = context.cookies("https://domainmetadata.com")
            if cookies and not on_auth_page:
                break
            time.sleep(2)

        cookies = context.cookies("https://domainmetadata.com")
        if not cookies:
            context.close()
            raise RuntimeError(
                "No browser session cookies found. Complete login in the opened browser and retry."
            )
        cookie_header = "; ".join(
            f"{c.get('name')}={c.get('value')}"
            for c in cookies
            if c.get("name") and c.get("value") is not None
        )
        if not cookie_header:
            context.close()
            raise RuntimeError(
                "No usable browser cookies found. Complete login in the opened browser and retry."
            )
        data, _ = _download_bytes(url, cookie_header)
        context.close()
    return data


def _looks_like_domain(value: str) -> bool:
    s = (value or "").strip().lower()
    if not s or " " in s:
        return False
    if "://" in s:
        s = s.split("://", 1)[-1].split("/", 1)[0]
    s = s.rstrip(".")
    if "." not in s:
        return False
    return bool(re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", s))


def _score_candidate_file(path: Path) -> tuple[int, int, int]:
    """
    Score extracted candidate files by how much they look like a domain feed.
    Higher is better: (domain_like_rows, filename_bonus, size_bytes)
    """
    filename = path.name.lower()
    filename_bonus = 0
    if "domain" in filename:
        filename_bonus += 4
    if "ai-domains" in filename or filename.startswith("ai-"):
        filename_bonus += 4
    if path.suffix.lower() == ".txt":
        filename_bonus += 1

    try:
        if path.suffix.lower() == ".txt":
            sample_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[:200]
            domain_like_rows = sum(1 for line in sample_lines if _looks_like_domain(line.split("#", 1)[0].split(",", 1)[0]))
            return (domain_like_rows, filename_bonus, int(path.stat().st_size))

        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[:200]
        if not lines:
            return (0, filename_bonus, int(path.stat().st_size))
        delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
        reader = csv.reader(lines, delimiter=delimiter)
        rows = list(reader)
        if not rows:
            return (0, filename_bonus, int(path.stat().st_size))
        header = [str(c or "").strip().lower() for c in rows[0]]
        domain_idx = None
        for i, col in enumerate(header):
            if col in {"domain", "domain_name", "name", "hostname", "url", "website", "host", "site"}:
                domain_idx = i
                filename_bonus += 6
                break

        data_rows = rows[1:] if domain_idx is not None else rows
        domain_like_rows = 0
        for row in data_rows:
            cells = [str(c or "").strip() for c in row]
            if domain_idx is not None and domain_idx < len(cells):
                if _looks_like_domain(cells[domain_idx]):
                    domain_like_rows += 1
            elif any(_looks_like_domain(cell) for cell in cells):
                domain_like_rows += 1
        return (domain_like_rows, filename_bonus, int(path.stat().st_size))
    except Exception:
        return (0, filename_bonus, int(path.stat().st_size))


def _pick_data_file_from_extracted_dir(directory: Path) -> Path:
    # Prefer the extracted file that most looks like a raw domain feed,
    # not simply the biggest CSV/TXT in the archive.
    candidates = list(directory.rglob("*.csv"))
    candidates += list(directory.rglob("*.CSV"))
    candidates += list(directory.rglob("*.txt"))
    candidates += list(directory.rglob("*.TXT"))
    candidates += list(directory.rglob("*.tsv"))
    candidates += list(directory.rglob("*.TSV"))
    if candidates:
        unique_candidates = list(dict.fromkeys(candidates))
        scored = sorted(unique_candidates, key=_score_candidate_file, reverse=True)
        return scored[0]

    raise ValueError(f"No CSV/TXT found inside ZIP after extract: {directory}")


def extract_zip_to_csv(zip_path: Path, work_dir: Path | None = None) -> Path:
    zip_path = zip_path.resolve()
    if not zip_path.is_file():
        raise FileNotFoundError(zip_path)
    base = work_dir or zip_path.parent / f"_extract_{zip_path.stem}"
    base.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(base)
    return _pick_data_file_from_extracted_dir(base)


def local_path_to_csv(path: Path) -> Path:
    path = path.resolve()
    if path.suffix.lower() == ".zip":
        return extract_zip_to_csv(path)
    return path


def _download_bytes(url: str, cookie: str | None) -> tuple[bytes, str]:
    host = urlparse(url).netloc.lower()
    is_dm = "domainmetadata.com" in host
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
        "Accept": (
            "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,"
            "image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"
        ),
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
    }
    if is_dm:
        headers.update(
            {
                "Referer": "https://domainmetadata.com/internet-domain-list",
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "same-origin",
                "Sec-Fetch-User": "?1",
                "Upgrade-Insecure-Requests": "1",
            }
        )
    if cookie:
        headers["Cookie"] = cookie
    r = requests.get(url, timeout=300, headers=headers, allow_redirects=True)
    r.raise_for_status()
    ct = (r.headers.get("Content-Type") or "").lower()
    return r.content, ct


def download_url_to_csv(
    url: str, downloads_dir: Path | None = None, cookie_header: str | None = None
) -> Path:
    """Download a feed URL; if it is a ZIP (DomainMetaData), extract and return path to CSV inside."""
    ddir = downloads_dir or (DATA_DIR / "downloads")
    ddir.mkdir(parents=True, exist_ok=True)

    host = urlparse(url).netloc.lower()
    is_dm = "domainmetadata.com" in host
    have_creds = bool(DOMAIN_METADATA_EMAIL and DOMAIN_METADATA_PASSWORD)
    use_browser_session = is_dm and DOMAIN_METADATA_USE_BROWSER_SESSION

    cookie: str | None = cookie_header or None
    used_password_login = False
    if is_dm and not cookie and have_creds and not use_browser_session:
        try:
            cookie = _cookie_header_from_playwright_login(
                DOMAIN_METADATA_EMAIL, DOMAIN_METADATA_PASSWORD
            )
            used_password_login = True
        except Exception as e:
            raise RuntimeError(
                "Playwright login failed. Set DOMAIN_METADATA_COOKIE (Cookie header from the browser "
                "Network tab on a successful .zip request), or check DOMAIN_METADATA_EMAIL / "
                f"DOMAIN_METADATA_PASSWORD. Original error: {e}"
            ) from e

    if use_browser_session:
        if not _playwright_installed():
            raise RuntimeError(
                "DOMAIN_METADATA_USE_BROWSER_SESSION is enabled but Playwright is not installed in this image. "
                "On Render, use DOMAIN_METADATA_COOKIE (Cookie from your browser on a successful .zip request) "
                "or set DOMAIN_METADATA_USE_BROWSER_SESSION=0."
            )
        data = _download_via_persistent_browser_session(url)
        content_type = "application/zip" if _is_zip_bytes(data) else "text/html"
    else:
        data, content_type = _download_bytes(url, cookie)

    # Manual cookie can be empty/expired: try password login once.
    if (
        is_dm
        and not _is_zip_bytes(data)
        and not _is_csv_text(data)
        and have_creds
        and not used_password_login
        and ("text/html" in content_type or _is_html_bytes(data))
    ):
        try:
            cookie = _cookie_header_from_playwright_login(
                DOMAIN_METADATA_EMAIL, DOMAIN_METADATA_PASSWORD
            )
        except Exception as e:
            raise RuntimeError(
                "The download returned HTML (login page). Set DOMAIN_METADATA_COOKIE on a real .zip request, or "
                f"check credentials. Playwright error: {e}"
            ) from e
        used_password_login = True
        data, content_type = _download_bytes(url, cookie)

    # Last resort for DomainMetaData: user-persistent browser profile.
    if (
        is_dm
        and not _is_zip_bytes(data)
        and not _is_csv_text(data)
        and not use_browser_session
        and ("text/html" in content_type or _is_html_bytes(data))
    ):
        if not _playwright_installed():
            raise RuntimeError(
                "DomainMetaData returned HTML (login or block) instead of a ZIP from this server. "
                "Set DOMAIN_METADATA_COOKIE on Render: copy the full Cookie header from DevTools → Network "
                "when your browser successfully loads the .zip. The production Docker image does not include Playwright."
            )
        data = _download_via_persistent_browser_session(url)
        content_type = "application/zip" if _is_zip_bytes(data) else "text/html"

    if not _is_zip_bytes(data) and not _is_csv_text(data):
        hint = "text/html" if _is_html_bytes(data) or "text/html" in content_type else "unknown"
        raise ValueError(
            f"Downloaded content is neither ZIP nor CSV (content-type: {content_type or 'missing'}, body looks like: {hint}). "
            "Copy the request Cookie from your browser (Network tab) into DOMAIN_METADATA_COOKIE, or check login credentials."
        )

    parsed = urlparse(url)
    tail = Path(parsed.path).name or "feed"
    if not tail.endswith((".zip", ".csv")):
        tail = tail + (".zip" if _is_zip_bytes(data) else ".csv")

    dest = ddir / tail
    dest.write_bytes(data)

    if _is_zip_bytes(data) or dest.suffix.lower() == ".zip":
        if dest.suffix.lower() != ".zip":
            dest = dest.with_suffix(".zip")
            dest.write_bytes(data)
        work = ddir / f"_work_{dest.stem}"
        return extract_zip_to_csv(dest, work_dir=work)

    return dest


def resolve_ingest_source(path_or_url: str) -> Path:
    s = path_or_url.strip()
    if s.startswith("http://") or s.startswith("https://"):
        return download_url_to_csv(s)
    return local_path_to_csv(Path(s))
