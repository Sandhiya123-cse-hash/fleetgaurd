"""Page 8: Reports and Analytics."""
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from services import reporting
from views import ui

LAYOUT = dict(margin=dict(t=30, b=10, l=10, r=10), height=320, legend=dict(orientation="h", y=-0.2))


def render(conn):
    st.title("Reports & Analytics")
    mttr, by_type = reporting.mean_resolution_hours(conn)
    rs = reporting.reassignment_stats(conn)
    c = st.columns(4)
    c[0].metric("Mean incident resolution", f"{mttr:.1f} h")
    c[1].metric("Reassignment success rate", f"{rs['success_rate']:.0f}%")
    c[2].metric("Auto reassignments", rs["auto_success"])
    c[3].metric("Manager-approved", rs["manager_approved"])
    st.caption(f"Reassignment attempts: {rs['attempts']} | awaiting/proposed: {rs['awaiting_or_proposed']} | "
               f"no safe replacement: {rs['no_replacement']} | blocked: {rs['blocked']}. History includes simulated past data.")

    a, b = st.columns(2)
    with a:
        st.subheader("Overdue trend (7 days)")
        t = reporting.overdue_trend(conn)
        fig = go.Figure()
        fig.add_bar(x=t["date"], y=t["late_returns"], name="Late returns", marker_color=ui.SERIES[0])
        fig.add_bar(x=t["date"], y=t["overdue_incidents"], name="Overdue incidents", marker_color=ui.SERIES[1])
        fig.update_layout(barmode="group", **LAYOUT)
        st.plotly_chart(fig, width="stretch")
    with b:
        st.subheader("Fleet utilization (+/-72h)")
        _veh, cat = reporting.utilization(conn)
        fig = px.bar(cat, x="category", y="utilization_pct", color_discrete_sequence=[ui.SERIES[0]], text="utilization_pct")
        fig.update_layout(yaxis_title="% of window booked", xaxis_title=None, **LAYOUT)
        st.plotly_chart(fig, width="stretch")

    a, b = st.columns(2)
    inc = reporting.incident_distribution(conn)
    with a:
        st.subheader("Incident distribution by type")
        if not inc.empty:
            d = inc.groupby(["type", "severity"]).size().reset_index(name="count")
            fig = px.bar(d, y="type", x="count", color="severity", orientation="h", color_discrete_map=ui.SEVERITY_CHART,
                         category_orders={"severity": ["Low", "Medium", "High", "Critical"]})
            fig.update_layout(yaxis_title=None, **LAYOUT)
            st.plotly_chart(fig, width="stretch")
    with b:
        st.subheader("Mean resolution time by type")
        if not by_type.empty:
            fig = px.bar(by_type, y="type", x="hours", orientation="h", color_discrete_sequence=[ui.SERIES[2]])
            fig.update_layout(yaxis_title=None, xaxis_title="hours", **LAYOUT)
            st.plotly_chart(fig, width="stretch")

    st.subheader("Download CSV reports")
    cols = st.columns(4)
    for i, name in enumerate(reporting.EXPORTS):
        cols[i % 4].download_button(f"⬇ {name}", reporting.export_csv(conn, name),
                                    file_name=f"fleetguard_{name.lower().replace(' ', '_')}.csv", mime="text/csv", key=f"dl{i}")
