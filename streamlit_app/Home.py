"""Phase 1: discovery dashboard — review scored .ai domains."""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from discovery.config import DEFAULT_DB_PATH
from discovery.database import db_session
from discovery.pipeline_phase1 import save_human_feedback
from discovery.scorer import StartupScorer


def save_human_feedback_bulk(db_path: str, domains: list[str], label: str) -> int:
    """Apply one label to many domains (kept here so Streamlit works without pipeline import drift)."""
    n = 0
    with db_session(db_path) as conn:
        for d in domains:
            cur = conn.execute(
                "UPDATE domains SET human_label = ?, updated_at = CURRENT_TIMESTAMP WHERE domain = ?",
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


def _fetch_labeled_metrics(conn) -> tuple[dict[str, int], list[tuple[int, float, int, int]]]:
    rows = conn.execute(
        """
        SELECT human_label, COUNT(*) AS c FROM domains
        WHERE human_label IS NOT NULL AND TRIM(human_label) != ''
        GROUP BY human_label
        """
    ).fetchall()
    counts: dict[str, int] = {r[0]: int(r[1]) for r in rows}
    precision_rows: list[tuple[int, float, int, int]] = []
    for threshold in (40, 60, 75, 90):
        real_c, spam_c = conn.execute(
            """
            SELECT
              SUM(CASE WHEN human_label = 'real' THEN 1 ELSE 0 END),
              SUM(CASE WHEN human_label = 'spam' THEN 1 ELSE 0 END)
            FROM domains
            WHERE human_label IN ('real', 'spam')
              AND COALESCE(score, 0) >= ?
            """,
            (threshold,),
        ).fetchone()
        rc = int(real_c or 0)
        sc = int(spam_c or 0)
        denom = rc + sc
        prec = (100.0 * rc / denom) if denom else 0.0
        precision_rows.append((threshold, prec, rc, denom))
    return counts, precision_rows


st.set_page_config(page_title="AI Startup Discovery", layout="wide")
st.title("AI Startup Discovery")
st.caption("Phase 1 — domains, website signals, and quick scores")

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
    n_total = conn.execute("SELECT COUNT(*) FROM domains").fetchone()[0]
    if n_total == 0:
        st.info(
            "No domains in the database yet. Ingest a list, then enrich:\n\n"
            "`python -m discovery.cli ingest path\\to\\your_file.txt`\n\n"
            "`python -m discovery.cli enrich-phase1 --limit 100`"
        )
        st.stop()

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
        ORDER BY datetime(updated_at) DESC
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
        ORDER BY datetime(created_at) DESC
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

pending = int(df["website_status"].eq("pending").sum()) if not df.empty else 0
if view_mode == "Browse all" and pending:
    st.warning(
        f"{pending} of {len(df)} listed domains are **not enriched yet** (no website fetch). "
        "Run `python -m discovery.cli enrich-phase1 --limit 100` to load titles and scores."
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
    "website_status",
    "human_label",
    "has_about_page",
    "has_hiring_page",
    "has_github_link",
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
