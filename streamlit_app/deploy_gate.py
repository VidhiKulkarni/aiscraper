"""Password gate for deployed Streamlit (optional).

Set environment variable STREAMLIT_GATE_PASSWORD. If unset, the app stays open (local dev).

Call require_deploy_password() immediately after st.set_page_config in each page.
"""

from __future__ import annotations

import os

import streamlit as st

_SESSION_KEY = "deploy_gate_ok"


def require_deploy_password() -> None:
    secret = (os.environ.get("STREAMLIT_GATE_PASSWORD") or "").strip()
    if not secret:
        return
    if st.session_state.get(_SESSION_KEY):
        return

    st.title("Sign in")
    st.caption("This deployment is password-protected.")
    with st.form("deploy_password_gate"):
        attempt = st.text_input("Password", type="password", autocomplete="current-password")
        submit = st.form_submit_button("Continue")
    if submit:
        if attempt == secret:
            st.session_state[_SESSION_KEY] = True
            st.rerun()
        st.error("Incorrect password.")
    st.stop()
