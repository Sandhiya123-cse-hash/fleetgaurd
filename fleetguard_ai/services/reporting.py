"""Reporting helpers: KPIs, chart data and CSV exports (all pandas DataFrames)."""
from datetime import timedelta

import pandas as pd

import config
from database import db


def df(conn, sql, params=()):
    return pd.DataFrame(db.q(conn, sql, params))


# --------------------------------------------------------------------------
# KPIs
# --------------------------------------------------------------------------
def overview_kpis(conn):
    now = db.get_now(conn)
    v = df(conn, "SELECT status FROM vehicles")
    counts = v["status"].value_counts().to_dict() if not v.empty else {}
    horizon = (now + timedelta(hours=config.CFG["upcoming_horizon_h"])).strftime(config.TIME_FMT)
    upcoming = conn.execute("SELECT COUNT(*) n FROM bookings WHERE status='Confirmed' AND pickup_at<=? AND pickup_at>=?",
                            (horizon, db.fmt(now - timedelta(hours=24)))).fetchone()["n"]
    return {
        "total": len(v),
        "available": counts.get("Available", 0),
        "on_rental": counts.get("On Rental", 0),
        "overdue": counts.get("Overdue", 0),
        "unsafe_or_immobilised": counts.get("Unsafe", 0) + counts.get("Immobilised", 0),
        "maintenance": counts.get("Under Maintenance", 0),
        "booked": counts.get("Booked", 0),
        "upcoming": upcoming,
        "open_incidents": conn.execute("SELECT COUNT(*) n FROM incidents WHERE status IN ('Open','Escalated')").fetchone()["n"],
        "pending_approvals": conn.execute("SELECT COUNT(*) n FROM escalations WHERE status IN ('Pending','In Review')").fetchone()["n"],
        "status_counts": counts,
    }


# --------------------------------------------------------------------------
# Charts
# --------------------------------------------------------------------------
def overdue_trend(conn, days=7):
    now = db.get_now(conn)
    rows = []
    inc = df(conn, "SELECT created_at FROM incidents WHERE type='Overdue Return'")
    late = df(conn, "SELECT expected_return_at FROM bookings WHERE return_status='Returned Late'")
    for i in range(days - 1, -1, -1):
        d = (now - timedelta(days=i)).date()
        n_inc = 0 if inc.empty else int((pd.to_datetime(inc["created_at"]).dt.date == d).sum())
        n_late = 0 if late.empty else int((pd.to_datetime(late["expected_return_at"]).dt.date == d).sum())
        rows.append({"date": d, "overdue_incidents": n_inc, "late_returns": n_late})
    return pd.DataFrame(rows)


def utilization(conn):
    """Share of the +/-72h window each category is booked/on rental (booked hours / available hours)."""
    now = db.get_now(conn)
    w0, w1 = now - timedelta(hours=72), now + timedelta(hours=72)
    veh = df(conn, "SELECT vehicle_id, category FROM vehicles")
    bk = df(conn, "SELECT vehicle_id, pickup_at, expected_return_at, status FROM bookings WHERE status IN ('Confirmed','Active','Completed')")
    hours = {vid: 0.0 for vid in veh["vehicle_id"]}
    for _, b in bk.iterrows():
        s, e = max(pd.to_datetime(b["pickup_at"]), w0), min(pd.to_datetime(b["expected_return_at"]), w1)
        if e > s:
            hours[b["vehicle_id"]] += (e - s).total_seconds() / 3600
    veh["utilization_pct"] = [round(min(100.0, hours[v] / 144 * 100), 1) for v in veh["vehicle_id"]]
    cat = veh.groupby("category")["utilization_pct"].mean().round(1).reset_index()
    return veh, cat


def incident_distribution(conn):
    d = df(conn, "SELECT type, severity, status FROM incidents")
    return d


def reassignment_stats(conn):
    rows = db.q(conn, "SELECT action_type, outcome FROM agent_actions "
                      "WHERE action_type IN ('REASSIGN_BOOKING','PROPOSE_REASSIGNMENT','ESCALATE_TO_MANAGER') ")
    auto_ok = sum(1 for r in rows if r["action_type"] == "REASSIGN_BOOKING" and r["outcome"] == "Success")
    blocked = sum(1 for r in rows if r["action_type"] == "REASSIGN_BOOKING" and r["outcome"] != "Success")
    proposed = sum(1 for r in rows if r["action_type"] == "PROPOSE_REASSIGNMENT")
    none_found = conn.execute("SELECT COUNT(*) n FROM escalations WHERE esc_type='No Safe Replacement'").fetchone()["n"]
    approved = conn.execute("SELECT COUNT(*) n FROM audit_logs WHERE event='BOOKING_REASSIGNED' AND details LIKE '%manager approved%'").fetchone()["n"]
    attempts = auto_ok + blocked + proposed + none_found
    total_ok = auto_ok + approved
    return {"attempts": attempts, "auto_success": auto_ok, "manager_approved": approved, "blocked": blocked,
            "awaiting_or_proposed": proposed, "no_replacement": none_found,
            "success_rate": round(100.0 * total_ok / attempts, 1) if attempts else 0.0}


def mean_resolution_hours(conn):
    d = df(conn, "SELECT type, created_at, resolved_at FROM incidents WHERE resolved_at IS NOT NULL")
    if d.empty:
        return 0.0, pd.DataFrame(columns=["type", "hours"])
    d["hours"] = (pd.to_datetime(d["resolved_at"]) - pd.to_datetime(d["created_at"])).dt.total_seconds() / 3600
    by_type = d.groupby("type")["hours"].mean().round(2).reset_index()
    return round(float(d["hours"].mean()), 2), by_type


# --------------------------------------------------------------------------
# CSV exports
# --------------------------------------------------------------------------
EXPORTS = {
    "Vehicles": "SELECT * FROM vehicles ORDER BY vehicle_id",
    "Bookings": "SELECT b.*, c.name AS customer_name, c.email, c.phone FROM bookings b JOIN customers c ON c.customer_id=b.customer_id ORDER BY b.booking_id",
    "Incidents": "SELECT * FROM incidents ORDER BY incident_id DESC",
    "Escalations": "SELECT * FROM escalations ORDER BY escalation_id DESC",
    "Notifications": "SELECT * FROM notifications ORDER BY notification_id DESC",
    "Agent actions": "SELECT * FROM agent_actions ORDER BY action_id DESC",
    "Audit log": "SELECT * FROM audit_logs ORDER BY log_id DESC",
}


def export_csv(conn, name):
    return df(conn, EXPORTS[name]).to_csv(index=False).encode("utf-8")
