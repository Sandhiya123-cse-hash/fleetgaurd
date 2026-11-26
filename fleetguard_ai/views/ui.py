"""Shared UI helpers: styling, colours, flash messages, tables."""
import pandas as pd
import streamlit as st

import config

# Chart palette: validated categorical order (blue, orange, aqua, yellow)
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#6250d6"]

STATUS_COLORS = {
    "Available": "#d7f0e4", "Booked": "#dbe8f9", "On Rental": "#e2dcf6", "Overdue": "#fde0c8",
    "Under Maintenance": "#ececec", "Unsafe": "#f9d2d2", "Immobilised": "#f4b8b8",
}
STATUS_CHART = {  # darker, for plotly
    "Available": "#1baf7a", "Booked": "#2a78d6", "On Rental": "#6250d6", "Overdue": "#eb6834",
    "Under Maintenance": "#8a8a85", "Unsafe": "#e34948", "Immobilised": "#a32020",
}
SEVERITY_COLORS = {"Low": "#dbe8f9", "Medium": "#fdf0c4", "High": "#fde0c8", "Critical": "#f9d2d2"}
SEVERITY_CHART = {"Low": "#2a78d6", "Medium": "#eda100", "High": "#eb6834", "Critical": "#e34948"}

CSS = """
<style>
.block-container {padding-top: 1.4rem; max-width: 1400px;}
.fg-banner {background:#f1f0ed; border:1px solid #dcdad4; border-radius:8px; padding:6px 12px;
            font-size:0.82rem; color:#52514e; margin-bottom:0.6rem;}
.fg-card {border:1px solid #dcdad4; border-radius:10px; padding:12px 16px; background:#fff; margin-bottom:10px;}
.fg-step {display:inline-block; padding:2px 10px; border-radius:999px; background:#dbe8f9; color:#0b3b78;
          font-size:0.78rem; margin-right:6px; font-weight:600;}
.fg-pill {display:inline-block; padding:1px 9px; border-radius:999px; font-size:0.75rem; font-weight:600;}
div[data-testid="stMetric"] {background:#fff; border:1px solid #dcdad4; border-radius:10px; padding:10px 14px;}
</style>
"""


def inject_css():
    st.markdown(CSS, unsafe_allow_html=True)


def banner():
    st.markdown(f'<div class="fg-banner">&#9888; {config.SIM_LABEL} Notifications are logged in-app only.</div>',
                unsafe_allow_html=True)


# ---- flash messages survive a rerun --------------------------------------
def flash(ok, message):
    st.session_state.setdefault("_flash", []).append((bool(ok), message))


def show_flash():
    for ok, msg in st.session_state.pop("_flash", []):
        (st.success if ok else st.error)(msg)


# ---- table styling --------------------------------------------------------
def _color_map(col, mapping):
    return [f"background-color: {mapping.get(v, '')}" for v in col]


def styled(df, status_cols=(), severity_cols=()):
    s = df.style
    for c in status_cols:
        if c in df.columns:
            s = s.apply(_color_map, mapping=STATUS_COLORS, subset=[c])
    for c in severity_cols:
        if c in df.columns:
            s = s.apply(_color_map, mapping=SEVERITY_COLORS, subset=[c])
    return s


def table(df, status_cols=(), severity_cols=(), height=None, **kw):
    if df is None or len(df) == 0:
        st.info("Nothing to show yet.")
        return
    if height:
        kw["height"] = height
    st.dataframe(styled(df, status_cols, severity_cols), width="stretch", hide_index=True, **kw)


def fmt_dt(s):
    return s[:16] if isinstance(s, str) else s


def manager_name():
    return st.session_state.get("manager", config.ALL_MANAGERS[0])


def pill(text, color):
    return f'<span class="fg-pill" style="background:{color}">{text}</span>'
