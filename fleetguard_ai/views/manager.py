"""Page 6: Manager Approval Center - the human-in-the-loop side of FleetGuard."""
import json

import streamlit as st

import config
from database import db
from services import escalation_service as es, fleet_monitor, reporting
from views import ui


def _done(res):
    ui.flash(res["ok"], res["message"])
    st.rerun()


def _card(conn, e, tab="q"):
    mgr = ui.manager_name()
    k = e["escalation_id"]
    K = lambda name: f"{tab}_{name}{k}"
    title = f"ESC-{k:03d} | {e['severity']} (risk {e['risk_score']:.0f}) | {e['esc_type']} | {e['vehicle_id'] or '-'} / {e['booking_id'] or '-'} | {e['status']}"
    with st.expander(title, expanded=False):
        st.write(e["description"])
        c = st.columns(3)
        c[0].caption(f"Assigned: {e['assigned_manager']}")
        c[1].caption(f"Created: {e['created_at']}")
        c[2].caption(f"Resolved: {e['resolved_at'] or '-'}")
        st.markdown("**Evidence / inspection notes**")
        st.code(e["evidence"] or "-", language=None)
        st.markdown(f"**Recommended next action:** {e['recommended_action']}")
        if e["manager_comments"]:
            st.info(f"Manager comments: {e['manager_comments']}")
        if e["status"] not in ("Pending", "In Review"):
            return

        if e["status"] == "Pending" and st.button("Start review", key=K("rev")):
            _done(es.set_in_review(conn, k, mgr))
        comment = st.text_input("Manager comment (required)", key=K("cm"))
        t = e["esc_type"]

        if t == "Reassignment Policy Exception":
            p = json.loads(e["proposal_json"])
            st.warning(f"Proposal: move {p['booking_id']} to {p['vehicle_id']} - needs approval because: " + "; ".join(p["approval_reasons"]))
            st.caption("Approval cannot bypass safety checks: availability, fuel/battery, safety status and overlaps are re-validated.")
            a = st.columns(3)
            if a[0].button("✅ Approve reassignment", key=K("ap"), type="primary"):
                _done(es.approve_reassignment(conn, k, mgr, comment))
            if a[1].button("❌ Reject proposal", key=K("rj")):
                _done(es.reject_reassignment(conn, k, mgr, comment))
            if a[2].button("❌ Reject and cancel booking", key=K("rjc")):
                _done(es.reject_reassignment(conn, k, mgr, comment, cancel_booking=True))

        elif t == "No Safe Replacement":
            st.error("No vehicle passed every automatic check. Choose manually (hard safety checks still apply) or cancel.")
            opts = [v["vehicle_id"] for v in fleet_monitor.list_vehicles(conn)]
            vid = st.selectbox("Replacement vehicle", opts, key=K("mv"))
            a = st.columns(2)
            if a[0].button("Assign selected vehicle", key=K("ma"), type="primary"):
                _done(es.manager_manual_reassign(conn, k, vid, mgr, comment))
            if a[1].button("Cancel booking with notice", key=K("mc")):
                _done(es.reject_reassignment(conn, k, mgr, comment, cancel_booking=True))

        elif t == "Damage Dispute":
            outcome = st.selectbox("Outcome", ["Customer liable", "Company liable", "Dismissed - no damage"], key=K("out"))
            if st.button("Resolve dispute", key=K("rd"), type="primary"):
                _done(es.resolve_dispute(conn, k, outcome, mgr, comment))
            st.caption("The vehicle stays on hold after resolution until you return it to service.")

        elif t in ("Vehicle Immobilisation", "Critical Safety Incident"):
            st.caption("Release a restricted vehicle only after every blocker is confirmed.")
            ck = st.columns(3)
            insp = ck[0].checkbox("Safety inspection passed", key=K("i"))
            svc = ck[1].checkbox("Service completed", key=K("s"))
            rep = ck[2].checkbox("Repairs completed", key=K("r"))
            a = st.columns(2)
            if a[0].button("Return vehicle to service", key=K("rts"), type="primary"):
                _done(es.return_to_service(conn, e["vehicle_id"], mgr, comment, insp, svc, rep))
            if a[1].button("Keep out of service (Under Maintenance)", key=K("oos")):
                _done(es.mark_out_of_service(conn, e["vehicle_id"], mgr, comment))

        # Any escalation: manager can close the incident (safety rules still enforced inside close_incident)
        if st.button("Close incident", key=K("cl")):
            _done(es.close_incident(conn, e["incident_id"], mgr, comment))


def render(conn):
    st.title("Manager Approval Center")
    st.caption(f"Acting as **{ui.manager_name()}**. The agent can never resolve damage disputes, lift immobilisations, "
               "return unsafe vehicles to service or approve exceptions - only the actions on this page can.")
    tabs = st.tabs(["Pending queue", "Damage disputes", "Immobilisation / safety", "Resolved", "Audit trail"])
    pending = es.list_escalations(conn, ["Pending", "In Review"])
    with tabs[0]:
        if not pending:
            st.success("Nothing waiting for a manager.")
        for e in pending:
            _card(conn, e)
    with tabs[1]:
        items = [e for e in pending if e["esc_type"] == "Damage Dispute"]
        st.info("No open damage disputes.") if not items else [_card(conn, e, 'x') for e in items]
    with tabs[2]:
        items = [e for e in pending if e["esc_type"] in ("Vehicle Immobilisation", "Critical Safety Incident")]
        st.info("No open immobilisation or safety escalations.") if not items else [_card(conn, e, 'x') for e in items]
    with tabs[3]:
        done = es.list_escalations(conn, ["Resolved", "Rejected"])
        d = reporting.df(conn, "SELECT escalation_id, esc_type, vehicle_id, booking_id, severity, status, assigned_manager, "
                               "manager_comments, created_at, resolved_at FROM escalations WHERE status IN ('Resolved','Rejected') "
                               "ORDER BY escalation_id DESC")
        ui.table(d, severity_cols=["severity"])
    with tabs[4]:
        a = reporting.df(conn, "SELECT ts, actor, event, entity_type, entity_id, details FROM audit_logs ORDER BY log_id DESC LIMIT 200")
        ui.table(a, height=450)
