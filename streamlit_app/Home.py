"""Phase 1: discovery dashboard — review scored .ai domains."""

from __future__ import annotations

import re
import subprocess
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_APP_DIR = Path(__file__).resolve().parent
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from deploy_gate import require_deploy_password
from discovery.config import DATA_DIR, DEFAULT_DB_PATH, describe_database_for_ui, is_network_database_url
from discovery.database import db_session, first_cell
from discovery.domain_ingestion import DomainIngestor, extract_domains_from_source
from discovery.enrichment_orchestrator import EnrichmentOrchestrator
from discovery.pipeline_phase1 import run_phase1_enrichment
from discovery.pipeline_phase1 import save_human_feedback
from discovery.scorer import StartupScorer


def _is_postgres_conn(conn) -> bool:
    return conn.__class__.__module__.startswith("psycopg")


def save_human_feedback_bulk(db_path: str, domains: list[str], label: str) -> int:
    """Apply one label to many domains (kept here so Streamlit works without pipeline import drift)."""
    n = 0
    with db_session(db_path) as conn:
        ph = "%s" if _is_postgres_conn(conn) else "?"
        for d in domains:
            cur = conn.execute(
                f"UPDATE domains SET human_label = {ph}, updated_at = CURRENT_TIMESTAMP WHERE domain = {ph}",
                (label, d.lower().strip()),
            )
            n += cur.rowcount
        conn.commit()
    return n


def _df_from_query(conn, sql: str, params: tuple = ()) -> pd.DataFrame:
    """Execute a query and return a DataFrame — works with both sqlite3 and psycopg3 dict_row."""
    cur = conn.execute(sql, params) if params else conn.execute(sql)
    cols = [d[0] for d in (cur.description or [])]
    rows = cur.fetchall()
    if not rows:
        return pd.DataFrame(columns=cols)
    if isinstance(rows[0], dict):
        return pd.DataFrame(rows, columns=cols)
    return pd.DataFrame([tuple(r) for r in rows], columns=cols)


def _safe_text(val: object) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and pd.isna(val):
        return ""
    return str(val).strip()


def _safe_int(val: object, default: int = 0) -> int:
    if val is None:
        return default
    try:
        if isinstance(val, float) and pd.isna(val):
            return default
        text = str(val).strip()
        if not text:
            return default
        return int(float(text))
    except (TypeError, ValueError):
        return default


def _label_mask(df: pd.DataFrame, label_filter: list[str]) -> pd.Series:
    if not label_filter:
        return pd.Series(True, index=df.index)
    m = pd.Series(False, index=df.index)
    hl = df["human_label"]
    if "Unlabeled" in label_filter:
        m = m | hl.isna() | (hl.astype(str).str.strip() == "")
    if "Real" in label_filter:
        m = m | (hl == "real")
    if "Spam" in label_filter:
        m = m | (hl == "spam")
    if "Unsure" in label_filter:
        m = m | (hl == "unsure")
    return m


def _parse_dims(reasoning: object) -> dict[str, float]:
    text = _safe_text(reasoning)
    out = {
        "vertical": 0.0,
        "commercial": 0.0,
        "maturity": 0.0,
        "founder": 0.0,
        "momentum": 0.0,
        "specificity": 0.0,
    }
    if not text:
        return out
    for key in out:
        m = re.search(rf"{key}:([0-9]+(?:\.[0-9]+)?)", text)
        if m:
            try:
                out[key] = float(m.group(1))
            except ValueError:
                pass
    return out


def _fetch_labeled_metrics(conn) -> tuple[dict[str, int], list[tuple[int, float, int, int]]]:
    rows = conn.execute(
        """
        SELECT human_label, COUNT(*) AS c FROM domains
        WHERE human_label IS NOT NULL AND TRIM(human_label) != ''
        GROUP BY human_label
        """
    ).fetchall()
    counts: dict[str, int] = {
        str(r["human_label"]): int(r["c"] or 0) for r in rows
    }
    precision_rows: list[tuple[int, float, int, int]] = []
    ph = "%s" if _is_postgres_conn(conn) else "?"
    for threshold in (40, 60, 75, 90):
        row = conn.execute(
            f"""
            SELECT
              SUM(CASE WHEN human_label = 'real' THEN 1 ELSE 0 END) AS rc,
              SUM(CASE WHEN human_label = 'spam' THEN 1 ELSE 0 END) AS sc
            FROM domains
            WHERE human_label IN ('real', 'spam')
              AND COALESCE(score, 0) >= {ph}
            """,
            (threshold,),
        ).fetchone()
        rc = int((row["rc"] if row else None) or 0)
        sc = int((row["sc"] if row else None) or 0)
        denom = rc + sc
        prec = (100.0 * rc / denom) if denom else 0.0
        precision_rows.append((threshold, prec, rc, denom))
    return counts, precision_rows


def _domains_where_clause(conn, domains: list[str]) -> tuple[str, tuple]:
    domains = [str(d).lower().strip() for d in domains if str(d).strip()]
    ph = "%s" if _is_postgres_conn(conn) else "?"
    placeholders = ", ".join(ph for _ in domains)
    return f"domain IN ({placeholders})", tuple(domains)


def _phase2_candidates_for_domains(db_path: str, domains: list[str], limit: int) -> list[str]:
    if not domains:
        return []
    with db_session(db_path) as conn:
        where_clause, params = _domains_where_clause(conn, domains)
        limit_ph = "%s" if _is_postgres_conn(conn) else "?"
        rows = conn.execute(
            f"""
            SELECT domain
            FROM domains
            WHERE {where_clause}
              AND website_status = 'alive'
              AND COALESCE(score, 0) >= 40
              AND COALESCE(TRIM(last_enriched), '') = ''
            ORDER BY COALESCE(score, 0) DESC, updated_at DESC
            LIMIT {limit_ph}
            """,
            params + (limit,),
        ).fetchall()
    return [str(r["domain"]) for r in rows]


def _run_uploaded_feed_pipeline(
    db_path: str,
    uploaded: Any,
    *,
    phase1_limit: int,
    run_phase2: bool,
    phase2_limit: int,
) -> dict[str, Any]:
    """Save upload, ingest, enrich uploaded domains only, and return upload-specific stats."""
    upload_dir = DATA_DIR / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    raw_name = (getattr(uploaded, "name", None) or "feed.zip").strip() or "feed.zip"
    safe_name = Path(raw_name).name
    if not safe_name or safe_name in (".", ".."):
        safe_name = "feed.zip"
    dest = upload_dir / f"ui_upload_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}_{safe_name}"
    dest.write_bytes(uploaded.getvalue())
    uploaded_domains = extract_domains_from_source(dest)
    unique_domains = len(uploaded_domains)

    ingest = DomainIngestor(db_path)
    n_new = ingest.ingest_daily_domains(dest)
    n_p1 = run_phase1_enrichment(
        db_path,
        limit=max(1, int(phase1_limit)),
        domains=uploaded_domains,
    )
    n_p2 = 0
    if run_phase2:
        orch = EnrichmentOrchestrator(db_path=db_path)
        p2_domains = _phase2_candidates_for_domains(db_path, uploaded_domains, max(1, int(phase2_limit)))
        if p2_domains:
            n_p2 = orch.batch_enrich(p2_domains)
    return {
        "file_name": safe_name,
        "unique_domains": int(unique_domains),
        "ingested": int(n_new),
        "duplicates": max(0, int(unique_domains) - int(n_new)),
        "phase1": int(n_p1),
        "phase2": int(n_p2),
        "uploaded_domains": uploaded_domains,
    }


def _fetch_domain_counts(db_path: str) -> dict[str, int]:
    with db_session(db_path) as conn:
        total = int(first_cell(conn.execute("SELECT COUNT(*) AS cnt FROM domains").fetchone()) or 0)
        alive = int(
            first_cell(
                conn.execute("SELECT COUNT(*) AS cnt FROM domains WHERE website_status = 'alive'").fetchone()
            )
            or 0
        )
        pending = int(
            first_cell(
                conn.execute("SELECT COUNT(*) AS cnt FROM domains WHERE website_status IS NULL").fetchone()
            )
            or 0
        )
    return {"total": total, "alive": alive, "pending": pending}


def _fetch_uploaded_results_df(db_path: str, domains: list[str], limit: int = 200) -> pd.DataFrame:
    if not domains:
        return pd.DataFrame()
    with db_session(db_path) as conn:
        where_clause, params = _domains_where_clause(conn, domains)
        limit_ph = "%s" if _is_postgres_conn(conn) else "?"
        return _df_from_query(
            conn,
            f"""
            SELECT
                domain,
                html_title,
                meta_description,
                text_excerpt,
                website_status,
                COALESCE(score, 0) AS score,
                score_rationale,
                human_label,
                registered_date,
                created_at,
                updated_at
            FROM domains
            WHERE {where_clause}
            ORDER BY updated_at DESC, COALESCE(score, 0) DESC
            LIMIT {limit_ph}
            """,
            params + (limit,),
        )


def _fetch_home_rows_df(conn, *, domains: list[str] | None = None, review_queue: bool = False, limit: int = 500) -> pd.DataFrame:
    where_parts: list[str] = []
    params: tuple = ()
    if domains:
        where_clause, domain_params = _domains_where_clause(conn, domains)
        where_parts.append(where_clause)
        params += domain_params
    if review_queue:
        where_parts.append("(human_label IS NULL OR TRIM(human_label) = '')")
        where_parts.append("website_status IS NOT NULL")
        where_parts.append("TRIM(website_status) != ''")

    limit_ph = "%s" if _is_postgres_conn(conn) else "?"
    sql = f"""
        SELECT
            domain,
            registered_date,
            html_title,
            meta_description,
            website_status,
            has_about_page,
            has_hiring_page,
            has_github_link,
            has_email_contact,
            text_excerpt,
            score,
            score_rationale,
            human_label,
            created_at
        FROM domains
    """
    if where_parts:
        sql += " WHERE " + " AND ".join(where_parts)
    sql += (
        f" ORDER BY COALESCE(score, 0) DESC LIMIT {limit_ph}"
        if review_queue
        else f" ORDER BY created_at DESC LIMIT {limit_ph}"
    )
    return _df_from_query(conn, sql, params + (limit,))


def _render_last_pipeline_result(db_path: str) -> None:
    result = st.session_state.get("last_pipeline_result")
    if not result:
        return

    counts = _fetch_domain_counts(db_path)
    summary = (
        f"Last run: **{result['file_name']}** at {result['completed_at']} UTC. "
        f"File contained **{result['unique_domains']}** unique domains; inserted **{result['ingested']}** new "
        f"and matched **{result['duplicates']}** already in the database. "
        f"Phase 1 updated **{result['phase1']}** uploaded domains, phase 2 updated **{result['phase2']}**."
    )
    db_summary = (
        f"Database now has **{counts['total']}** domains, **{counts['alive']}** marked alive, "
        f"and **{counts['pending']}** still pending phase 1."
    )

    if result["ingested"] == 0 and result["phase1"] == 0 and result["phase2"] == 0:
        st.warning(
            summary
            + " No visible change was made. This means the uploaded domains were already present and none of "
            + "those uploaded rows were still pending enrichment.\n\n"
            + db_summary
        )
    else:
        st.success(summary + "\n\n" + db_summary)

    preview = ", ".join((result.get("uploaded_domains") or [])[:10])
    if preview:
        st.caption(f"Parsed domain preview: `{preview}`")

    upload_df = _fetch_uploaded_results_df(db_path, result.get("uploaded_domains") or [])
    if not upload_df.empty:
        upload_df = upload_df.copy()
        upload_df["domain"] = upload_df["domain"].astype(str)
        upload_df = upload_df[upload_df["domain"].str.contains(r"\.", regex=True, na=False)]
        upload_df["score"] = pd.to_numeric(upload_df["score"], errors="coerce")
        if upload_df.empty:
            return
        st.subheader("Last Upload Results")
        st.caption("Most recently updated rows from the uploaded file.")
        status_counts = upload_df["website_status"].fillna("pending").astype(str).value_counts()
        mc1, mc2, mc3, mc4 = st.columns(4)
        with mc1:
            st.metric("Uploaded rows shown", len(upload_df))
        with mc2:
            st.metric("Alive", int(status_counts.get("alive", 0)))
        with mc3:
            st.metric("Pending", int(status_counts.get("pending", 0) + status_counts.get("None", 0)))
        with mc4:
            st.metric(
                "Filtered/Parked",
                int(status_counts.get("filtered_out", 0) + status_counts.get("parked", 0)),
            )

        compact_df = upload_df[
            ["domain", "html_title", "website_status", "score", "human_label", "registered_date", "updated_at"]
        ].copy()
        compact_df["score"] = compact_df["score"].fillna(0).astype(int)
        st.dataframe(compact_df, use_container_width=True, hide_index=True)

        detail_options = compact_df["domain"].astype(str).tolist()
        if detail_options:
            selected_upload_domain = st.selectbox(
                "Inspect uploaded domain",
                detail_options,
                key="last_upload_domain",
            )
            row = upload_df[upload_df["domain"] == selected_upload_domain].iloc[0]
            score_val = row.get("score")
            score_display = _safe_int(score_val)
            c1, c2 = st.columns(2)
            with c1:
                st.write(f"**Domain:** `{selected_upload_domain}`")
                st.write(f"**Title:** {_safe_text(row.get('html_title')) or '—'}")
                st.write(f"**Status:** {_safe_text(row.get('website_status')) or 'pending'}")
                st.write(f"**Score:** {score_display}/100")
            with c2:
                st.write(f"**Registered:** {_safe_text(row.get('registered_date')) or '—'}")
                st.write(f"**Updated:** {_safe_text(row.get('updated_at')) or '—'}")
                st.link_button("Open uploaded domain", f"https://{selected_upload_domain}")
            st.write(f"**Rationale:** {_safe_text(row.get('score_rationale')) or 'Not enriched yet.'}")
            st.write(f"**Description:** {_safe_text(row.get('meta_description')) or '—'}")
            excerpt = _safe_text(row.get("text_excerpt"))
            if excerpt:
                st.text_area(
                    "Uploaded domain excerpt",
                    excerpt[:1200],
                    height=140,
                    disabled=True,
                    key="last_upload_excerpt",
                )


def _render_feed_upload(db_path: str, *, expanded: bool) -> None:
    with st.expander(
        "Upload feed (ZIP / CSV / TXT) — ingest + phase 1 (+ optional phase 2)",
        expanded=expanded,
    ):
        st.caption(
            "Drop a DomainMetaData `.zip`, or a CSV/TXT with a domain column. "
            "Runs ingest, then website fetch + scoring (phase 1). Phase 2 uses external APIs if configured."
        )
        uploaded = st.file_uploader(
            "Feed file",
            type=["zip", "csv", "txt", "tsv"],
            key="home_feed_upload",
        )
        c1, c2 = st.columns(2)
        with c1:
            p1_limit = st.number_input(
                "Phase 1 batch size",
                min_value=10,
                max_value=2000,
                value=150,
                step=10,
                key="home_p1_limit",
            )
        with c2:
            run_p2 = st.checkbox("Run phase 2 after phase 1", value=False, key="home_run_p2")
        p2_limit = st.number_input(
            "Phase 2 batch size",
            min_value=5,
            max_value=200,
            value=40,
            step=5,
            key="home_p2_limit",
            disabled=not run_p2,
        )
        if st.button(
            "Run ingest & enrichment",
            type="primary",
            disabled=uploaded is None,
            key="home_run_pipeline",
        ):
            try:
                with st.spinner("Running pipeline — this can take several minutes…"):
                    result = _run_uploaded_feed_pipeline(
                        db_path,
                        uploaded,
                        phase1_limit=int(p1_limit),
                        run_phase2=bool(run_p2),
                        phase2_limit=int(p2_limit),
                    )
                result["completed_at"] = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
                st.session_state["last_pipeline_result"] = result
                st.rerun()
            except Exception as e:
                st.error(f"{type(e).__name__}: {e}")
                st.code(traceback.format_exc())


st.set_page_config(page_title="AI Startup Discovery", layout="wide")
require_deploy_password()
st.title("AI Startup Discovery")
st.caption("Phase 1 — domains, website signals, and quick scores")

if is_network_database_url(DEFAULT_DB_PATH):
    st.sidebar.caption("**Database**")
    st.sidebar.caption(describe_database_for_ui(DEFAULT_DB_PATH))
    db_path = DEFAULT_DB_PATH
else:
    db_path = st.sidebar.text_input("Database path", value=DEFAULT_DB_PATH)

if "queue_idx" not in st.session_state:
    st.session_state.queue_idx = 0
if "last_view_mode" not in st.session_state:
    st.session_state.last_view_mode = None

view_mode = st.sidebar.radio("View mode", ["Browse all", "Review queue"], horizontal=False)

if view_mode != st.session_state.last_view_mode:
    st.session_state.queue_idx = 0
    st.session_state.last_view_mode = view_mode

label_filter = ["Unlabeled", "Real", "Spam", "Unsure"]
score_lo, score_hi = 0, 100
bulk_mode = False
if view_mode == "Browse all":
    label_filter = st.sidebar.multiselect(
        "Show labels",
        ["Unlabeled", "Real", "Spam", "Unsure"],
        default=["Unlabeled", "Real", "Spam", "Unsure"],
    )
    score_lo, score_hi = st.sidebar.slider("Score range", 0, 100, (0, 100))
    bulk_mode = st.sidebar.checkbox("Bulk label mode")

last_upload_domains = st.session_state.get("last_pipeline_result", {}).get("uploaded_domains") or []
only_last_upload = False
if view_mode == "Browse all" and last_upload_domains:
    only_last_upload = st.checkbox("Only last upload domains", value=True)

with db_session(db_path) as conn:
    n_total = int(first_cell(conn.execute("SELECT COUNT(*) AS cnt FROM domains").fetchone()) or 0)

_render_feed_upload(db_path, expanded=(n_total == 0))
_render_last_pipeline_result(db_path)

if n_total == 0:
    st.info(
        "No domains in the database yet. **Use \"Upload feed\" above** to drop a DomainMetaData `.zip` "
        "(or CSV/TXT) and run ingest + enrichment in one step.\n\n"
        "**Alternatively (Shell):**  \n"
        "`python -m discovery.cli ingest`  \n"
        "`python -m discovery.cli enrich-phase1 --limit 100`  \n"
        "If remote ingest fails with HTML/login, set **`DOMAIN_METADATA_COOKIE`** in the service environment.\n\n"
        "**Local CLI:**  \n"
        "`python -m discovery.cli ingest path/to/your_file.zip`"
    )
    st.stop()

with db_session(db_path) as conn:
    labeled_counts, precision_rows = _fetch_labeled_metrics(conn)

    st.sidebar.subheader("System performance")
    total_labeled = sum(labeled_counts.values())
    st.sidebar.metric("Total labeled", total_labeled)
    st.sidebar.caption(
        f"Real: {labeled_counts.get('real', 0)} · Spam: {labeled_counts.get('spam', 0)} · "
        f"Unsure: {labeled_counts.get('unsure', 0)}"
    )
    st.sidebar.write("**Precision by score** (real ÷ real+spam)")
    for threshold, prec, rc, denom in precision_rows:
        if denom:
            st.sidebar.write(f"Score {threshold}+: **{prec:.0f}%** real ({rc}/{denom})")
        else:
            st.sidebar.write(f"Score {threshold}+: — (no real/spam labels yet)")

    export_df = _df_from_query(
        conn,
        """
        SELECT domain, html_title, COALESCE(score, 0) AS score, human_label
        FROM domains
        WHERE human_label IS NOT NULL AND TRIM(human_label) != ''
        ORDER BY updated_at DESC
        """,
    )

    if view_mode == "Review queue":
        df = _fetch_home_rows_df(conn, review_queue=True, limit=500)
    else:
        df = _fetch_home_rows_df(
            conn,
            domains=last_upload_domains if only_last_upload and last_upload_domains else None,
            review_queue=False,
            limit=500 if not (only_last_upload and last_upload_domains) else 5000,
        )

csv_bytes = export_df.to_csv(index=False).encode("utf-8")
st.sidebar.download_button(
    label="Export labeled CSV",
    data=csv_bytes,
    file_name=f"ai_startups_labeled_{datetime.now().date()}.csv",
    mime="text/csv",
)

if st.sidebar.button("Retrain ML model"):
    with st.spinner("Training (this may take a minute)…"):
        r = subprocess.run(
            [sys.executable, "-m", "discovery.cli", "--db", db_path, "train-ml"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
    if r.returncode == 0:
        st.sidebar.success(r.stdout.strip() or "Model trained.")
    else:
        st.sidebar.error(r.stderr.strip() or r.stdout.strip() or "Training failed.")


def score_row(row: pd.Series) -> tuple[int, str]:
    ws = row.get("website_status")
    if ws is None or (isinstance(ws, float) and pd.isna(ws)) or str(ws).strip() == "":
        return 0, "Not enriched yet — run enrich-phase1"
    d = row.to_dict()
    d["website_status"] = "alive" if ws == "alive" else "dead"
    return StartupScorer.score_domain(d)


scores = df.apply(score_row, axis=1, result_type="expand")
df["score"] = scores[0]
df["reasoning"] = scores[1]
df["website_status"] = df["website_status"].fillna("pending")
dims = df["reasoning"].apply(_parse_dims).apply(pd.Series)
df = pd.concat([df, dims], axis=1)

if view_mode == "Browse all" and only_last_upload and last_upload_domains:
    df = df[df["domain"].isin(last_upload_domains)]

pending = int(df["website_status"].eq("pending").sum()) if not df.empty else 0
if view_mode == "Browse all" and pending:
    st.warning(
        f"{pending} of {len(df)} listed domains are **not enriched yet** (no website fetch). "
        "Use **Upload feed** (collapsed section at the top) to run phase 1 from a file, "
        "or run `python -m discovery.cli enrich-phase1 --limit 100` in Shell."
    )

label_map_ui = {"Not sure": "unsure", "Yes — real": "real", "No — spam": "spam"}

# --- Review queue (full focus) ---
if view_mode == "Review queue":
    if df.empty:
        st.info(
            "No unlabeled domains in the queue (or none fetched yet). "
            "Enrich more rows in **Browse all**, or label remaining items."
        )
        st.stop()

    nq = len(df)
    st.session_state.queue_idx = max(0, min(int(st.session_state.queue_idx), nq - 1))
    idx = st.session_state.queue_idx
    row = df.iloc[idx]
    dom = str(row["domain"])

    cnav1, cnav2, cnav3 = st.columns([1, 2, 1])
    with cnav1:
        if st.button("⬅️ Previous", disabled=idx <= 0) and idx > 0:
            st.session_state.queue_idx = idx - 1
            st.rerun()
    with cnav2:
        st.markdown(f"**{idx + 1}** / {nq} — unlabeled, by score")
    with cnav3:
        if st.button("Next ➡️", disabled=idx >= nq - 1) and idx < nq - 1:
            st.session_state.queue_idx = idx + 1
            st.rerun()

    st.subheader("Review")
    m1, m2 = st.columns(2)
    with m1:
        st.metric("Score", f"{int(row['score'])}/100")
        st.write(f"**Domain:** `{dom}`")
        st.write(f"**Title:** {_safe_text(row.get('html_title')) or '—'}")
        st.write(f"**Status:** {_safe_text(row.get('website_status')) or '—'}")
    with m2:
        st.write(f"**Registered:** {_safe_text(row.get('registered_date')) or '—'}")
        st.link_button("Open site", f"https://{dom}")

    st.write(f"**Rationale:** {_safe_text(row.get('reasoning')) or '—'}")
    st.write(f"**Description:** {_safe_text(row.get('meta_description')) or '—'}")
    excerpt = _safe_text(row.get("text_excerpt"))
    if excerpt:
        st.text_area("Excerpt", excerpt[:1200], height=160, disabled=True)

    b1, b2, b3 = st.columns(3)
    with b1:
        if st.button("Yes — real", type="primary", key="q_real"):
            if save_human_feedback(db_path, dom, "real"):
                st.rerun()
            else:
                st.error("Save failed.")
    with b2:
        if st.button("Not sure", key="q_unsure"):
            if save_human_feedback(db_path, dom, "unsure"):
                st.rerun()
            else:
                st.error("Save failed.")
    with b3:
        if st.button("No — spam", key="q_spam"):
            if save_human_feedback(db_path, dom, "spam"):
                st.rerun()
            else:
                st.error("Save failed.")

    st.stop()

# --- Browse all ---
col1, col2, col3 = st.columns(3)
with col1:
    min_score = st.slider("Min score", 0, 100, 0)
with col2:
    sort_by = st.selectbox("Sort by", ["Score", "Recently added"])
with col3:
    status_filter = st.selectbox(
        "Website status",
        [
            "all",
            "pending (not fetched)",
            "alive",
            "all interesting (alive + dead)",
        ],
    )

filtered = df.copy()
if status_filter == "alive":
    filtered = filtered[filtered["website_status"] == "alive"]
elif status_filter == "all interesting (alive + dead)":
    filtered = filtered[filtered["website_status"].isin(["alive", "dead"])]
elif status_filter == "pending (not fetched)":
    filtered = filtered[filtered["website_status"] == "pending"]

filtered = filtered[_label_mask(filtered, label_filter)]
score_lower = max(min_score, score_lo)
filtered = filtered[(filtered["score"] >= score_lower) & (filtered["score"] <= score_hi)]
if sort_by == "Score":
    filtered = filtered.sort_values("score", ascending=False)
else:
    filtered = filtered.sort_values("created_at", ascending=False)

st.subheader("Results")
display_cols = [
    "domain",
    "html_title",
    "score",
    "vertical",
    "commercial",
    "maturity",
    "founder",
    "momentum",
    "specificity",
    "website_status",
    "human_label",
    "registered_date",
]
st.dataframe(
    filtered[display_cols],
    use_container_width=True,
    hide_index=True,
)

if bulk_mode and not filtered.empty:
    st.subheader("Bulk label")
    bulk_pick = st.multiselect(
        "Select domains (max 50)",
        filtered["domain"].tolist(),
        max_selections=50,
    )
    bulk_label_ui = st.radio("Label as", ["Yes — real", "No — spam", "Not sure"], horizontal=True)
    if st.button(f"Apply label to {len(bulk_pick)} domain(s)"):
        if not bulk_pick:
            st.warning("Select at least one domain.")
        else:
            lab = label_map_ui[bulk_label_ui]
            n = save_human_feedback_bulk(db_path, bulk_pick, lab)
            st.success(f"Updated {n} row(s).")
            st.rerun()

st.subheader("Details & feedback")
options = filtered["domain"].tolist()
if not options:
    st.warning("No rows match filters.")
    st.stop()

selected = st.selectbox("Domain", options)
row = filtered[filtered["domain"] == selected].iloc[0]

c1, c2 = st.columns(2)
with c1:
    st.metric("Score", f"{int(row['score'])}/100")
    st.write(f"**Title:** {_safe_text(row.get('html_title')) or '—'}")
    st.write(f"**Status:** {_safe_text(row.get('website_status')) or '—'}")
with c2:
    st.write(f"**Registered:** {_safe_text(row.get('registered_date')) or '—'}")
    st.write(f"**Label:** {_safe_text(row.get('human_label')) or '—'}")

st.write(
    "**Thesis dims:** "
    f"vertical {float(row.get('vertical') or 0):.1f} | "
    f"commercial {float(row.get('commercial') or 0):.1f} | "
    f"maturity {float(row.get('maturity') or 0):.1f} | "
    f"founder {float(row.get('founder') or 0):.1f} | "
    f"momentum {float(row.get('momentum') or 0):.1f} | "
    f"specificity {float(row.get('specificity') or 0):.1f}"
)
st.write(f"**Rationale:** {_safe_text(row.get('reasoning')) or '—'}")
st.write(f"**Description:** {_safe_text(row.get('meta_description')) or '—'}")
excerpt = _safe_text(row.get("text_excerpt"))
if excerpt:
    st.text_area("Excerpt", excerpt[:1200], height=160)

feedback = st.radio(
    "Human review",
    ["Not sure", "Yes — real", "No — spam"],
    horizontal=True,
)
if st.button("Save feedback"):
    if save_human_feedback(db_path, selected, label_map_ui[feedback]):
        st.success("Saved.")
    else:
        st.error("Could not save (domain missing?).")

st.link_button("Open site", f"https://{selected}")
