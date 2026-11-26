"""Page 5: Incident Management."""
import json

import pandas as pd
import streamlit as st

from database import db
from services import incident_engine, reporting
from views import ui


def render(conn):
    st.title("Incident Management")
    d = reporting.df(conn, "SELECT * FROM incidents ORDER BY incident_id DESC")
    if d.empty:
        st.info("No incidents yet. Run the agent from the AI Agent Center.")
        return
    d["ID"] = d["incident_id"].map(lambda i: f"INC-{i:04d}")
    f = st.columns(4)
    sev = f[0].multiselect("Severity", ["Low", "Medium", "High", "Critical"])
    typ = f[1].multiselect("Type", incident_engine.ALL_TYPES)
    veh = f[2].multiselect("Vehicle", sorted(d["vehicle_id"].dropna().unique()))
    sts = f[3].multiselect("Status", ["Open", "Escalated", "Resolved", "Closed"], default=["Open", "Escalated"])
    if sev:
        d = d[d["severity"].isin(sev)]
    if typ:
        d = d[d["type"].isin(typ)]
    if veh:
        d = d[d["vehicle_id"].isin(veh)]
    if sts:
        d = d[d["status"].isin(sts)]
    d = d.sort_values(["risk_score"], ascending=False)
    ui.table(d[["ID", "type", "severity", "risk_score", "vehicle_id", "booking_id", "status", "created_at", "resolved_at"]],
             severity_cols=["severity"], height=360)

    st.subheader("Incident detail")
    if d.empty:
        return
    pick = st.selectbox("Incident", d["ID"].tolist())
    row = d[d["ID"] == pick].iloc[0]
    st.markdown(f"**{row['type']}** | {row['severity']} | risk **{row['risk_score']:.0f}/100** | status **{row['status']}**")
    st.write(row["description"])
    if pd.notna(row["summary"]) and row["summary"]:
        st.info("Summary: " + str(row["summary"]))
    det = json.loads(row["details_json"] or "{}")
    if det.get("breakdown"):
        st.caption("Risk breakdown: " + ", ".join(f"{k} {v}" for k, v in det["breakdown"].items() if v))
    st.caption(f"Created {row['created_at']} | Updated {row['updated_at']} | Resolved {row['resolved_at'] if pd.notna(row['resolved_at']) else '-'}")
    if pd.notna(row["resolution_notes"]) and row["resolution_notes"]:
        st.success("Resolution: " + str(row["resolution_notes"]))
    if row["requires_human"]:
        st.warning("This incident type needs human authorisation to resolve (see Manager Approval Center).")
    acts = reporting.df(conn, "SELECT created_at, action_type, rule_id, outcome, details FROM agent_actions WHERE incident_id=? ORDER BY action_id",
                        (int(row["incident_id"]),))
    st.markdown("**Agent actions on this incident**")
    ui.table(acts)
