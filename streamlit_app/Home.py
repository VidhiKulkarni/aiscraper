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
from discovery.domain_ingestion import DomainIngestor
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


def _safe_text(val: object) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and pd.isna(val):
        return ""
    return str(val).strip()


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


def _run_uploaded_feed_pipeline(
    db_path: str,
    uploaded: Any,
    *,
    phase1_limit: int,
    run_phase2: bool,
    phase2_limit: int,
) -> tuple[int, int, int]:
    """Save upload, ingest, phase 1; optionally phase 2. Returns (new_ingest_rows, phase1_updates, phase2_updates)."""
    upload_dir = DATA_DIR / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    raw_name = (getattr(uploaded, "name", None) or "feed.zip").strip() or "feed.zip"
    safe_name = Path(raw_name).name
    if not safe_name or safe_name in (".", ".."):
        safe_name = "feed.zip"
    dest = upload_dir / f"ui_upload_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}_{safe_name}"
    dest.write_bytes(uploaded.getvalue())

    ingest = DomainIngestor(db_path)
    n_new = ingest.ingest_daily_domains(dest)
    n_p1 = run_phase1_enrichment(db_path, limit=max(1, int(phase1_limit)))
    n_p2 = 0
    if run_phase2:
        orch = EnrichmentOrchestrator(db_path=db_path)
        n_p2 = orch.enrich_new_domains_batch(limit=max(1, int(phase2_limit)), min_phase1_score=40)
    return int(n_new), int(n_p1), int(n_p2)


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
                    n_i, n_p1, n_p2 = _run_uploaded_feed_pipeline(
                        db_path,
                        uploaded,
                        phase1_limit=int(p1_limit),
                        run_phase2=bool(run_p2),
                        phase2_limit=int(p2_limit),
                    )
                st.success(
                    f"Done — **{n_i}** new domains from file · **{n_p1}** phase-1 updates · **{n_p2}** phase-2 updates."
                )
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

with db_session(db_path) as conn:
    n_total = int(first_cell(conn.execute("SELECT COUNT(*) AS cnt FROM domains").fetchone()) or 0)

_render_feed_upload(db_path, expanded=(n_total == 0))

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

    export_df = pd.read_sql_query(
        """
        SELECT domain, html_title, COALESCE(score, 0) AS score, human_label
        FROM domains
        WHERE human_label IS NOT NULL AND TRIM(human_label) != ''
        ORDER BY updated_at DESC
        """,
        conn,
    )

    browse_sql = """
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
        ORDER BY created_at DESC
        LIMIT 500
        """
    queue_sql = """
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
        WHERE (human_label IS NULL OR TRIM(human_label) = '')
          AND website_status IS NOT NULL
          AND TRIM(website_status) != ''
        ORDER BY COALESCE(score, 0) DESC
        LIMIT 500
        """

    if view_mode == "Review queue":
        df = pd.read_sql_query(queue_sql, conn)
    else:
        df = pd.read_sql_query(browse_sql, conn)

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
