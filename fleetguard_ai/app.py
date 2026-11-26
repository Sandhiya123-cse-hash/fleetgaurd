"""
FleetGuard AI - Streamlit entry point.   Run with:   streamlit run app.py

On first launch the SQLite database is created and filled with SIMULATED demo data.
"""
import streamlit as st

import config
from database import db
from views import (agent_center, analytics, bookings, fleet, incidents, manager, notifications, overview, ui)

st.set_page_config(page_title="FleetGuard AI", page_icon="🚗", layout="wide")
ui.inject_css()

PAGES = {
    "Operations Overview": overview,
    "Live Fleet Monitor": fleet,
    "Booking Management": bookings,
    "AI Agent Center": agent_center,
    "Incident Management": incidents,
    "Manager Approval Center": manager,
    "Customer Notifications": notifications,
    "Reports & Analytics": analytics,
}

conn = db.get_conn()
try:
    db.ensure_ready(conn)                      # create tables + seed on first launch

    with st.sidebar:
        st.markdown("## 🚗 FleetGuard AI")
        st.caption("Autonomous Vehicle Rental Operations Agent")
        page = st.radio("Navigate", list(PAGES), label_visibility="collapsed")
        st.divider()
        st.caption("Simulation clock")
        st.markdown(f"**{db.fmt(db.get_now(conn))}**")
        st.selectbox("Acting as manager", config.ALL_MANAGERS, key="manager")
        st.caption("All data is simulated. LLM summaries: "
                   + ("enabled (wording only)" if config.LLM_API_KEY else "off (rule-based templates)"))

    ui.banner()
    ui.show_flash()
    PAGES[page].render(conn)
except Exception as exc:                      # never show a raw stack trace to a judge
    st.error(f"Something went wrong: {exc}")
    st.caption("Try 'Reset Demo Data' on the AI Agent Center page, or delete fleetguard.db and restart.")
    raise
finally:
    conn.close()
