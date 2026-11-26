"""Page 1: Operations Overview."""
import plotly.express as px
import streamlit as st

from database import db
from services import agent, reporting
from views import ui


def render(conn):
    st.title("Operations Overview")
    k = reporting.overview_kpis(conn)
    run = agent.latest_run(conn)
    if run and run["finished_at"]:
        st.caption(f"Last agent run: {run['finished_at']} (sim time) - {run['trigger']} - "
                   f"{run['incidents_detected']} situations, {run['actions_completed']} actions done, "
                   f"{run['actions_pending']} awaiting manager, {run['failures']} failures")
    else:
        st.caption("The agent has not run yet. Open 'AI Agent Center' and press Run Agent Now.")

    c = st.columns(4)
    c[0].metric("Total vehicles", k["total"])
    c[1].metric("Available", k["available"])
    c[2].metric("On rental", k["on_rental"])
    c[3].metric("Overdue", k["overdue"])
    c = st.columns(4)
    c[0].metric("Unsafe / immobilised", k["unsafe_or_immobilised"])
    c[1].metric("Upcoming bookings (36h)", k["upcoming"])
    c[2].metric("Open incidents", k["open_incidents"])
    c[3].metric("Pending manager approvals", k["pending_approvals"])

    left, right = st.columns([1, 1.4])
    with left:
        st.subheader("Fleet status")
        counts = k["status_counts"]
        if counts:
            import pandas as pd
            d = pd.DataFrame({"status": list(counts), "vehicles": list(counts.values())})
            fig = px.pie(d, names="status", values="vehicles", hole=0.55, color="status",
                         color_discrete_map=ui.STATUS_CHART)
            fig.update_traces(textinfo="value", sort=False)
            fig.update_layout(margin=dict(t=10, b=10, l=10, r=10), height=320, legend=dict(orientation="h", y=-0.1))
            st.plotly_chart(fig, width="stretch")
    with right:
        st.subheader("Open incidents by risk")
        inc = reporting.df(conn, "SELECT incident_id, type, severity, risk_score, vehicle_id, booking_id, status "
                                 "FROM incidents WHERE status IN ('Open','Escalated') ORDER BY risk_score DESC LIMIT 8")
        if not inc.empty:
            inc.insert(0, "ID", inc.pop("incident_id").map(lambda i: f"INC-{i:04d}"))
        ui.table(inc, severity_cols=["severity"], height=320)

    st.subheader("Recent agent actions")
    acts = reporting.df(conn, "SELECT created_at, action_type, target, rule_id, outcome, details FROM agent_actions "
                              "WHERE run_id IS NOT NULL ORDER BY action_id DESC LIMIT 10")
    ui.table(acts)
