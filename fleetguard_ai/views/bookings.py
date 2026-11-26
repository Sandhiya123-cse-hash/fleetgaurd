"""Page 3: Booking Management."""
from datetime import datetime, timedelta

import streamlit as st

import config
from database import db
from services import booking_engine, fleet_monitor, incident_engine, reassignment_engine, reporting
from views import ui


def _dt_input(label, default, key):
    c1, c2 = st.columns(2)
    d = c1.date_input(f"{label} date", default.date(), key=f"{key}_d")
    t = c2.time_input(f"{label} time", default.time().replace(second=0, microsecond=0), key=f"{key}_t", step=900)
    return datetime.combine(d, t)


def render(conn):
    st.title("Booking Management")
    now = db.get_now(conn)
    tabs = st.tabs(["All bookings", "Create", "Edit / Cancel", "Upcoming alerts & reassignment"])

    # ---------------- all bookings ----------------
    with tabs[0]:
        b = reporting.df(conn, """SELECT b.booking_id, c.name AS customer, c.phone, b.vehicle_id, b.original_vehicle_id,
                                         b.category, b.pickup_branch, b.pickup_at, b.expected_return_at, b.actual_return_at,
                                         b.return_status, b.duration_hours, b.status, b.notification_status
                                  FROM bookings b JOIN customers c ON c.customer_id=b.customer_id ORDER BY b.pickup_at DESC""")
        f = st.columns(3)
        sts = f[0].multiselect("Status", ["Confirmed", "Active", "Completed", "Cancelled"], default=["Confirmed", "Active"])
        q = f[1].text_input("Search booking / customer / vehicle")
        if sts:
            b = b[b["status"].isin(sts)]
        if q:
            b = b[b[["booking_id", "customer", "vehicle_id"]].apply(lambda c: c.str.contains(q, case=False)).any(axis=1)]
        st.caption("Customer names, e-mails and phone numbers are fictional sample data.")
        ui.table(b, height=450)

    # ---------------- create ----------------
    with tabs[1]:
        st.subheader("Create a booking")
        vehicles = fleet_monitor.list_vehicles(conn)
        label = {v["vehicle_id"]: f"{v['vehicle_id']} - {v['model']} ({v['category']}, {v['branch']}) [{v['status']}]" for v in vehicles}
        with st.form("create_booking"):
            c = st.columns(3)
            name = c[0].text_input("Customer name")
            email = c[1].text_input("E-mail (fictional)", placeholder="name@example.com")
            phone = c[2].text_input("Phone (fictional)", placeholder="+91 90000 00000")
            vid = st.selectbox("Vehicle", list(label), format_func=label.get)
            pickup = _dt_input("Pickup", now + timedelta(hours=3), "new_p")
            ret = _dt_input("Return", now + timedelta(hours=27), "new_r")
            notes = st.text_input("Notes (optional)")
            if st.form_submit_button("Validate & confirm booking", type="primary"):
                r = booking_engine.create_booking(conn, name, email, phone, vid, pickup, ret, notes)
                ui.flash(r["ok"], r["message"])
                st.rerun()

    # ---------------- edit / cancel ----------------
    with tabs[2]:
        st.subheader("Edit or cancel a Confirmed booking")
        conf = db.q(conn, "SELECT booking_id, vehicle_id, pickup_at FROM bookings WHERE status='Confirmed' ORDER BY pickup_at")
        if not conf:
            st.info("No confirmed bookings.")
        else:
            bid = st.selectbox("Booking", [x["booking_id"] for x in conf],
                               format_func=lambda i: next(f"{x['booking_id']} - {x['vehicle_id']} - {x['pickup_at'][:16]}" for x in conf if x["booking_id"] == i))
            cur = booking_engine.get_booking(conn, bid)
            st.write(f"**{cur['customer_name']}** | {cur['category']} | {cur['vehicle_id']}")
            same_cat = [v["vehicle_id"] for v in fleet_monitor.list_vehicles(conn) if v["category"] == cur["category"]]
            with st.form("edit_booking"):
                vid = st.selectbox("Vehicle (same category)", same_cat, index=same_cat.index(cur["vehicle_id"]))
                p = _dt_input("Pickup", db.parse(cur["pickup_at"]), f"ed_p_{bid}")
                r_ = _dt_input("Return", db.parse(cur["expected_return_at"]), f"ed_r_{bid}")
                if st.form_submit_button("Save changes (validated)"):
                    res = booking_engine.edit_booking(conn, bid, p, r_, vid)
                    ui.flash(res["ok"], res["message"])
                    st.rerun()
            reason = st.text_input("Cancellation reason", "Cancelled at customer request", key="cancel_reason")
            if st.button("Cancel this booking"):
                res = booking_engine.cancel_booking(conn, bid, reason)
                ui.flash(res["ok"], res["message"] + (" Customer notification logged (simulated)." if res["ok"] else ""))
                st.rerun()

    # ---------------- alerts ----------------
    with tabs[3]:
        st.subheader("Upcoming bookings at risk")
        risks = incident_engine.detect_bookings_at_risk(conn, now) + incident_engine.detect_booking_conflicts(conn, now)
        if not risks:
            st.success("No upcoming bookings are at risk right now.")
        for c in sorted(risks, key=lambda c: -(c.score or 0)):
            incident_engine.score_candidate(c)
            with st.expander(f"{c.severity.upper()} | {c.booking_id} on {c.vehicle_id} | risk {c.score:.0f}", expanded=False):
                st.write(c.description)
                plan = reassignment_engine.plan_reassignment(conn, c.booking_id, now)
                st.markdown(f"**Recommendation:** {plan.reason}")
                if plan.candidates:
                    rows = [{"Vehicle": x.vehicle_id, "Model": x.model, "Category": x.category, "Branch": x.branch,
                             "Level %": x.level_pct, "Distance km": x.distance_km, "Rank score": x.score,
                             "Auto-OK": "Yes" if x.auto_ok else "Needs manager: " + "; ".join(x.approval_reasons)} for x in plan.candidates[:6]]
                    ui.table(__import__("pandas").DataFrame(rows))
                if plan.rejected:
                    with st.popover("Why were other vehicles rejected?"):
                        for vid_, reasons in plan.rejected:
                            st.write(f"**{vid_}**: {reasons[0]}")
                if plan.outcome == "auto":
                    if st.button(f"Apply recommended reassignment to {plan.best.vehicle_id}", key=f"apply_{c.booking_id}"):
                        r = reassignment_engine.apply_reassignment(conn, c.booking_id, plan.best.vehicle_id, "operator",
                                                                   f"Operator applied recommendation ({c.type})")
                        ui.flash(r["ok"], r["message"])
                        st.rerun()
                elif plan.outcome == "needs_approval":
                    st.warning("This option needs a manager. Run the agent to send it to the Manager Approval Center.")
                else:
                    st.error("No safe replacement exists. Run the agent to escalate.")

        st.subheader("Reassignment history")
        h = reporting.df(conn, """SELECT b.booking_id, b.original_vehicle_id AS original, b.vehicle_id AS replacement,
                                         b.pickup_branch, b.reassignment_reason AS reason, 'Reassigned' AS result
                                  FROM bookings b WHERE b.original_vehicle_id IS NOT NULL ORDER BY b.booking_id""")
        ui.table(h)
