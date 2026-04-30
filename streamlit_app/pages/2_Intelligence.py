"""Phase 2 — enriched signals and confidence scores."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from discovery.config import DEFAULT_DB_PATH
from discovery.database import db_session

st.set_page_config(page_title="AI Startup Intelligence", layout="wide")
st.title("AI Startup Intelligence")
st.caption("Phase 2 — LinkedIn, GitHub, hiring, social (when APIs are configured)")

db_path = st.sidebar.text_input("Database path", value=DEFAULT_DB_PATH, key="db2")

today = pd.Timestamp.utcnow().normalize()
start_default = today - pd.Timedelta(days=365)

with st.sidebar:
    all_time = st.checkbox("All time (ignore date filter)", value=True)
    dr = st.date_input("Created after", value=start_default.date(), disabled=all_time)
    min_score = st.slider("Min confidence (phase 1 or 2)", 0, 100, 0)
    hiring_only = st.checkbox("Hiring only", False)
    github_only = st.checkbox("GitHub org", False)

date_str = dr.isoformat() if hasattr(dr, "isoformat") else str(dr)

base_sql = """
SELECT
    d.domain,
    d.html_title,
    COALESCE(d.score_overall, d.score, 0) AS eff_score,
    d.category,
    d.created_at,
    d.score_breakdown,
    d.website_status,
    l.company_name,
    l.employee_count,
    l.linkedin_url,
    g.org_name,
    g.public_repos,
    h.is_hiring,
    h.job_count,
    s.twitter_handle,
    s.twitter_followers,
    s.product_hunt_found
FROM domains d
LEFT JOIN domain_linkedin l ON d.id = l.domain_id
LEFT JOIN domain_github g ON d.id = g.domain_id
LEFT JOIN domain_hiring h ON d.id = h.domain_id
LEFT JOIN domain_social s ON d.id = s.domain_id
"""
where_parts: list[str] = ["COALESCE(d.score_overall, d.score, 0) >= ?"]
params: list = [min_score]
if not all_time:
    where_parts.insert(0, "date(d.created_at) >= date(?)")
    params.insert(0, date_str)
if hiring_only:
    where_parts.append("h.is_hiring = 1")
if github_only:
    where_parts.append("g.org_found = 1")
query = base_sql + " WHERE " + " AND ".join(where_parts) + " ORDER BY eff_score DESC"

with db_session(db_path) as conn:
    df = pd.read_sql_query(query, conn, params=params)

if df.empty:
    with db_session(db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM domains").fetchone()[0]
        alive = conn.execute(
            "SELECT COUNT(*) FROM domains WHERE website_status = 'alive'"
        ).fetchone()[0]
        p2 = conn.execute(
            "SELECT COUNT(*) FROM domains WHERE last_enriched IS NOT NULL AND TRIM(last_enriched) != ''"
        ).fetchone()[0]
    st.warning(
        "No rows match the current filters (date + min score + optional hiring/GitHub)."
    )
    st.info(
        f"Database: **{total:,}** domains total, **{alive:,}** marked `alive` after phase 1, "
        f"**{p2:,}** with phase-2 enrichment (`last_enriched` set).\n\n"
        "1. Run **`python -m discovery.cli enrich-phase1 --limit 100`** so domains have scores.\n\n"
        "2. Optionally run **`python -m discovery.cli enrich-phase2 --limit 20`** for LinkedIn/GitHub/social columns.\n\n"
        "3. In the sidebar, try **min confidence = 0** and **All time**."
    )
    st.stop()

st.subheader("Overview")
c1, c2, c3, c4 = st.columns(4)
with c1:
    st.metric("Rows", len(df))
with c2:
    st.metric("Hiring", int((df["is_hiring"] == 1).sum()))
with c3:
    st.metric("GitHub org", int(df["org_name"].notna().sum()))
with c4:
    st.metric("Avg score", f"{df['eff_score'].mean():.0f}")

display_df = df[
    [
        "domain",
        "html_title",
        "eff_score",
        "category",
        "company_name",
        "is_hiring",
        "org_name",
        "twitter_handle",
    ]
].copy()
display_df.columns = [
    "Domain",
    "Title",
    "Score",
    "Category",
    "LinkedIn",
    "Hiring",
    "GitHub org",
    "Twitter",
]
st.dataframe(display_df, use_container_width=True, hide_index=True)

st.subheader("Detail")
pick = st.selectbox("Startup", df["domain"].tolist())
row = df[df["domain"] == pick].iloc[0]

a, b, c = st.columns(3)
with a:
    st.metric("Score", f"{int(row['eff_score'])}/100")
    st.write(f"**Category:** {row.get('category') or '—'}")
with b:
    st.write(f"**LinkedIn:** {row.get('company_name') or '—'}")
    st.write(f"**Employees:** {row.get('employee_count') if pd.notna(row.get('employee_count')) else '—'}")
with c:
    st.write(f"**GitHub:** {row.get('org_name') or '—'}")
    st.write(f"**Repos (stored):** {row.get('public_repos') if pd.notna(row.get('public_repos')) else '—'}")

bd_raw = row.get("score_breakdown")
if isinstance(bd_raw, str) and bd_raw.strip():
    try:
        bd = json.loads(bd_raw)
        st.bar_chart(pd.Series(bd))
    except json.JSONDecodeError:
        st.write("No breakdown JSON.")
else:
    st.write("Run phase-2 enrichment to populate score breakdown.")

st.link_button("Website", f"https://{pick}")
if row.get("linkedin_url"):
    st.link_button("LinkedIn page", str(row["linkedin_url"]))
if row.get("org_name"):
    st.link_button("GitHub org", f"https://github.com/{row['org_name']}")
