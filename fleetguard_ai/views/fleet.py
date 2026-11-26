"""Page 2: Live Fleet Monitor."""
import plotly.graph_objects as go
import streamlit as st

import config
from database import db
from services import fleet_monitor, reporting, simulation
from views import ui


def render(conn):
    st.title("Live Fleet Monitor")
    st.caption("SIMULATED telemetry. No real vehicles are tracked.")

    if st.button("📡 Simulate Telemetry Update", type="primary"):
        r = simulation.telemetry_update(conn)
        ui.flash(r["ok"], r["message"] + " Run the agent to process the changes.")
        st.rerun()

    v = reporting.df(conn, "SELECT * FROM vehicles ORDER BY vehicle_id")
    f = st.columns(4)
    q = f[0].text_input("Search (ID, model, registration)")
    status = f[1].multiselect("Status", config.VEHICLE_STATUSES)
    branch = f[2].multiselect("Branch", list(config.BRANCHES))
    cat = f[3].multiselect("Category", config.CATEGORIES)
    if q:
        m = v[["vehicle_id", "model", "registration"]].apply(lambda col: col.str.contains(q, case=False)).any(axis=1)
        v = v[m]
    if status:
        v = v[v["status"].isin(status)]
    if branch:
        v = v[v["branch"].isin(branch)]
    if cat:
        v = v[v["category"].isin(cat)]

    show = v.assign(
        level=v.apply(lambda r: f"{r['level_pct']:.0f}% {'battery' if r['fuel_type'] == 'Electric' else 'fuel'}", axis=1),
        last_update=v["last_telemetry_at"].map(ui.fmt_dt),
    )[["vehicle_id", "registration", "model", "category", "branch", "location_name", "level", "status",
       "service_due_date", "service_status", "damage_status", "safety_inspection_status", "current_booking_id", "last_update"]]
    ui.table(show, status_cols=["status"], height=430)

    left, right = st.columns([1.3, 1])
    with left:
        st.subheader("Simulated branch map")
        st.caption("Plain coordinate plot (works offline). Diamonds = branches, dots = simulated vehicle positions.")
        fig = go.Figure()
        for s, sub in v.groupby("status"):
            fig.add_trace(go.Scatter(x=sub["longitude"], y=sub["latitude"], mode="markers", name=s,
                                     text=sub["vehicle_id"] + " " + sub["model"], hoverinfo="text",
                                     marker=dict(size=11, color=ui.STATUS_CHART.get(s, "#888"),
                                                 line=dict(width=1.5, color="#fff"))))
        fig.add_trace(go.Scatter(x=[p[1] for p in config.BRANCHES.values()], y=[p[0] for p in config.BRANCHES.values()],
                                 mode="markers+text", text=list(config.BRANCHES), textposition="top center",
                                 name="Branch", marker=dict(symbol="diamond", size=15, color="#0b0b0b")))
        fig.update_layout(height=420, margin=dict(t=10, b=10, l=10, r=10), xaxis_title="longitude (simulated)",
                          yaxis_title="latitude (simulated)", legend=dict(orientation="h", y=-0.2))
        st.plotly_chart(fig, width="stretch")
    with right:
        st.subheader("Vehicle detail / simulated refuel")
        vid = st.selectbox("Vehicle", [x["vehicle_id"] for x in fleet_monitor.list_vehicles(conn)])
        d = fleet_monitor.get_vehicle(conn, vid)
        st.write(f"**{d['model']}** ({d['registration']}) - {d['category']}, {d['fuel_type']}")
        st.write(f"Status: **{d['status']}**" + (f" - {d['status_reason']}" if d["status_reason"] else ""))
        st.write(f"Inspection: {d['safety_inspection_status']} | Damage: {d['damage_status']} | Service due {d['service_due_date']}")
        if d["inspection_notes"]:
            st.caption(d["inspection_notes"])
        if st.button(f"Simulate refuel / charge for {vid}"):
            r = simulation.refuel(conn, vid)
            ui.flash(r["ok"], r["message"])
            st.rerun()
