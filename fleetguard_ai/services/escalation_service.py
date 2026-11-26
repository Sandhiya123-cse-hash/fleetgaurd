"""
Manager escalation workflow (human-in-the-loop).

The agent can CREATE escalations. Only the functions below - called from the
Manager Approval Center with a named manager and a comment - can:
    * approve / reject a reassignment proposal
    * mark a vehicle out of service
    * resolve a damage dispute
    * return a restricted vehicle to service / lift an immobilisation
    * close an incident that needs human authorisation
Nothing here is ever invoked automatically by the agent.
"""
import json

import config
from database import db
from services import booking_engine, fleet_monitor, reassignment_engine

RECOMMENDED = {
    "Damage Dispute": "Compare return photos with the customer's account, decide liability, then resolve the dispute with a comment. "
                      "The vehicle stays on hold until you clear it.",
    "Vehicle Immobilisation": "Review the immobilisation reason and contact the renter if the vehicle is rented. "
                              "Lift it only after you are satisfied it is safe/secure.",
    "Critical Safety Incident": "Keep the vehicle out of service until it is re-inspected and signed off by a manager.",
    "No Safe Replacement": "Choose a vehicle manually, contact the customer for a new time, or cancel the booking with notice.",
    "Reassignment Policy Exception": "Approve the proposed replacement if the category/price/pickup change is acceptable to the customer, otherwise reject.",
    "Critical Incident Review": "Review the incident and decide on the next step.",
}


def _need_comment(comment):
    if not comment or len(comment.strip()) < 3:
        return "A manager comment is required for this action."
    return None


def build_evidence(conn, vehicle_id, booking_id):
    """Simulated inspection notes + telemetry facts for the manager."""
    lines = ["(All evidence below is SIMULATED.)"]
    v = fleet_monitor.get_vehicle(conn, vehicle_id) if vehicle_id else None
    if v:
        lines.append(f"Vehicle {v['vehicle_id']} {v['model']} [{v['registration']}], status {v['status']}, "
                     f"{v['level_pct']:.0f}% {fleet_monitor.level_word(v)}, last telemetry {v['last_telemetry_at']}.")
        lines.append(f"Inspection: {v['safety_inspection_status']}. Damage: {v['damage_status']}. Service due {v['service_due_date']}.")
        if v["inspection_notes"]:
            lines.append(f"Inspection notes: {v['inspection_notes']}")
        if v["status_reason"]:
            lines.append(f"Status reason: {v['status_reason']}")
    if booking_id:
        b = booking_engine.get_booking(conn, booking_id)
        if b:
            lines.append(f"Booking {b['booking_id']} for {b['customer_name']}: {b['pickup_at'][:16]} -> "
                         f"{b['expected_return_at'][:16]} ({b['status']}).")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Create / read
# --------------------------------------------------------------------------
def create_escalation(conn, incident_id, esc_type, description, severity, risk_score,
                      vehicle_id=None, booking_id=None, proposal=None, recommended=None):
    """
    Create an escalation unless one already exists for this incident + type
    (so repeated agent runs never create duplicates). Returns (escalation_id, created).
    """
    existing = conn.execute(
        "SELECT escalation_id FROM escalations WHERE incident_id=? AND esc_type=?", (incident_id, esc_type)
    ).fetchone()
    if existing:
        return existing["escalation_id"], False
    manager = config.MANAGERS[config.ESCALATION_OWNER.get(esc_type, "ops")]
    now = db.fmt(db.get_now(conn))
    cur = conn.execute(
        """INSERT INTO escalations(incident_id, vehicle_id, booking_id, esc_type, description, severity, risk_score,
               evidence, recommended_action, proposal_json, assigned_manager, status, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,'Pending',?,?)""",
        (incident_id, vehicle_id, booking_id, esc_type, description, severity, risk_score,
         build_evidence(conn, vehicle_id, booking_id), recommended or RECOMMENDED.get(esc_type, ""),
         json.dumps(proposal) if proposal else None, manager, now, now),
    )
    conn.execute("UPDATE incidents SET status='Escalated', updated_at=? WHERE incident_id=? AND status='Open'", (now, incident_id))
    db.audit(conn, "agent", "ESCALATION_CREATED", "escalation", cur.lastrowid,
             f"{esc_type} for incident {incident_id}, assigned to {manager}")
    return cur.lastrowid, True


def get_escalation(conn, esc_id):
    return db.q1(conn, "SELECT * FROM escalations WHERE escalation_id=?", (esc_id,))


def list_escalations(conn, statuses=None):
    rows = db.q(conn, "SELECT * FROM escalations ORDER BY escalation_id DESC")
    if statuses:
        rows = [r for r in rows if r["status"] in statuses]
    return rows


def _finish(conn, esc, status, manager, comment, incident_status="Resolved", incident_note=None):
    now = db.fmt(db.get_now(conn))
    conn.execute(
        "UPDATE escalations SET status=?, manager_comments=?, updated_at=?, resolved_at=?, assigned_manager=? WHERE escalation_id=?",
        (status, comment, now, now, manager, esc["escalation_id"]),
    )
    if incident_status:
        conn.execute(
            "UPDATE incidents SET status=?, updated_at=?, resolved_at=?, resolution_notes=? WHERE incident_id=?",
            (incident_status, now, now, incident_note or comment, esc["incident_id"]),
        )
    db.audit(conn, manager, f"ESCALATION_{status.upper()}", "escalation", esc["escalation_id"], comment)


def set_in_review(conn, esc_id, manager):
    esc = get_escalation(conn, esc_id)
    if not esc or esc["status"] != "Pending":
        return {"ok": False, "message": "Only Pending escalations can be moved to In Review."}
    conn.execute("UPDATE escalations SET status='In Review', assigned_manager=?, updated_at=? WHERE escalation_id=?",
                 (manager, db.fmt(db.get_now(conn)), esc_id))
    db.audit(conn, manager, "ESCALATION_IN_REVIEW", "escalation", esc_id, "Manager started review")
    conn.commit()
    return {"ok": True, "message": f"Escalation ESC-{esc_id:03d} is now In Review."}


def _open(esc):
    return esc and esc["status"] in ("Pending", "In Review")


# --------------------------------------------------------------------------
# Reassignment decisions
# --------------------------------------------------------------------------
def approve_reassignment(conn, esc_id, manager, comment):
    """Approve the agent's proposal. All HARD safety checks are re-run - approval cannot bypass them."""
    esc = get_escalation(conn, esc_id)
    if not _open(esc) or not esc["proposal_json"]:
        return {"ok": False, "message": "This escalation has no open reassignment proposal."}
    err = _need_comment(comment)
    if err:
        return {"ok": False, "message": err}
    p = json.loads(esc["proposal_json"])
    res = reassignment_engine.apply_reassignment(
        conn, p["booking_id"], p["vehicle_id"], manager,
        f"Manager-approved reassignment: {'; '.join(p.get('approval_reasons', [])) or 'policy exception'}",
        approved_by_manager=True)
    if not res["ok"]:
        db.audit(conn, manager, "APPROVAL_BLOCKED", "escalation", esc_id, res["message"])
        conn.commit()
        return {"ok": False, "message": res["message"] + " The proposal was NOT applied."}
    _finish(conn, esc, "Resolved", manager, comment, "Resolved", f"Reassignment approved by {manager}: {comment}")
    conn.commit()
    return {"ok": True, "message": res["message"] + " Customer notifications created (simulated)."}


def manager_manual_reassign(conn, esc_id, vehicle_id, manager, comment):
    """Manager picks a vehicle by hand. Hard safety/availability checks still apply."""
    esc = get_escalation(conn, esc_id)
    if not _open(esc) or not esc["booking_id"]:
        return {"ok": False, "message": "This escalation has no booking to reassign."}
    err = _need_comment(comment)
    if err:
        return {"ok": False, "message": err}
    res = reassignment_engine.apply_reassignment(
        conn, esc["booking_id"], vehicle_id, manager, f"Manager-selected replacement: {comment}", approved_by_manager=True)
    if not res["ok"]:
        return res
    _finish(conn, esc, "Resolved", manager, comment, "Resolved", f"Manager reassigned to {vehicle_id}: {comment}")
    conn.commit()
    return {"ok": True, "message": res["message"]}


def reject_reassignment(conn, esc_id, manager, comment, cancel_booking=False):
    esc = get_escalation(conn, esc_id)
    if not _open(esc):
        return {"ok": False, "message": "This escalation is already closed."}
    err = _need_comment(comment)
    if err:
        return {"ok": False, "message": err}
    msg = "Proposal rejected; booking left unchanged."
    incident_status = None            # keep the incident open: the underlying problem still exists
    if cancel_booking and esc["booking_id"]:
        res = booking_engine.cancel_booking(conn, esc["booking_id"], "No suitable replacement vehicle available",
                                            actor=manager)
        msg = "Proposal rejected. " + res["message"]
        incident_status = "Resolved" if res["ok"] else None
    _finish(conn, esc, "Rejected", manager, comment, incident_status, f"Rejected by {manager}: {comment}")
    conn.commit()
    return {"ok": True, "message": msg}


# --------------------------------------------------------------------------
# Vehicle safety decisions (human only)
# --------------------------------------------------------------------------
def mark_out_of_service(conn, vehicle_id, manager, comment):
    err = _need_comment(comment)
    if err:
        return {"ok": False, "message": err}
    v = fleet_monitor.get_vehicle(conn, vehicle_id)
    if not v:
        return {"ok": False, "message": "Vehicle not found."}
    if v["status"] in fleet_monitor.LOCKED:
        return {"ok": True, "message": f"{vehicle_id} is already {v['status']} (a stricter restriction); left as is."}
    changed = fleet_monitor.set_vehicle_status(conn, vehicle_id, "Under Maintenance", manager, comment, human=True)
    conn.commit()
    return {"ok": True, "message": f"{vehicle_id} marked Under Maintenance." if changed else f"{vehicle_id} was already out of service."}


def resolve_dispute(conn, esc_id, outcome, manager, comment):
    """Resolve a damage dispute. Only a human can do this; the agent never does."""
    esc = get_escalation(conn, esc_id)
    if not _open(esc) or esc["esc_type"] != "Damage Dispute":
        return {"ok": False, "message": "This is not an open damage dispute."}
    err = _need_comment(comment)
    if err:
        return {"ok": False, "message": err}
    if outcome not in ("Customer liable", "Company liable", "Dismissed - no damage"):
        return {"ok": False, "message": "Choose an outcome for the dispute."}
    conn.execute("UPDATE vehicles SET damage_status='Assessed', inspection_notes=COALESCE(inspection_notes,'') || ? WHERE vehicle_id=?",
                 (f"\nDispute resolved by {manager}: {outcome}.", esc["vehicle_id"]))
    _finish(conn, esc, "Resolved", manager, f"{outcome}. {comment}", "Resolved", f"Dispute resolved - {outcome}. {comment}")
    conn.commit()
    return {"ok": True, "message": f"Dispute resolved: {outcome}. The vehicle stays on hold until you return it to service."}


def return_to_service(conn, vehicle_id, manager, comment, inspection_passed=False,
                      service_completed=False, repairs_done=False):
    """
    Manager releases a restricted vehicle (Unsafe / Immobilised / Under Maintenance).
    Every blocker must be explicitly confirmed - nothing is assumed.
    """
    err = _need_comment(comment)
    if err:
        return {"ok": False, "message": err}
    v = fleet_monitor.get_vehicle(conn, vehicle_id)
    if not v:
        return {"ok": False, "message": "Vehicle not found."}
    if v["status"] not in fleet_monitor.BLOCKED:
        return {"ok": False, "message": f"{vehicle_id} is not restricted (status {v['status']})."}
    now = db.get_now(conn)
    if v["damage_status"] == "Disputed":
        return {"ok": False, "message": "Blocked: resolve the damage dispute first."}
    if v["damage_status"] == "Major" and not repairs_done:
        return {"ok": False, "message": "Blocked: major damage - confirm repairs are completed."}
    if fleet_monitor.service_status_for(v["service_due_date"], now) == "Overdue" and not service_completed:
        return {"ok": False, "message": "Blocked: service is overdue - confirm service has been completed."}
    if (v["safety_inspection_status"] != "Passed" or v["status"] in fleet_monitor.LOCKED) and not inspection_passed:
        return {"ok": False, "message": "Blocked: confirm that a safety inspection has passed."}

    sets, params = ["safety_inspection_status='Passed'"], []
    if v["damage_status"] == "Major":
        sets.append("damage_status='None'")
    if service_completed:
        sets.append("service_due_date=?")
        params.append((now.replace(microsecond=0) + __import__("datetime").timedelta(days=180)).strftime(config.DATE_FMT))
    conn.execute(f"UPDATE vehicles SET {', '.join(sets)} WHERE vehicle_id=?", (*params, vehicle_id))
    fleet_monitor.set_vehicle_status(conn, vehicle_id, "Available", manager, f"Returned to service: {comment}", human=True)
    fleet_monitor.sync_statuses(conn, now)

    ts = db.fmt(now)
    for inc in db.q(conn, "SELECT * FROM incidents WHERE vehicle_id=? AND status IN ('Open','Escalated') "
                          "AND type IN ('Unsafe Vehicle','Vehicle Immobilised','Service Overdue')", (vehicle_id,)):
        conn.execute("UPDATE incidents SET status='Resolved', updated_at=?, resolved_at=?, resolution_notes=? WHERE incident_id=?",
                     (ts, ts, f"Vehicle returned to service by {manager}: {comment}", inc["incident_id"]))
    for esc in db.q(conn, "SELECT * FROM escalations WHERE vehicle_id=? AND status IN ('Pending','In Review') "
                          "AND esc_type IN ('Vehicle Immobilisation','Critical Safety Incident')", (vehicle_id,)):
        conn.execute("UPDATE escalations SET status='Resolved', manager_comments=?, updated_at=?, resolved_at=? WHERE escalation_id=?",
                     (f"Vehicle returned to service: {comment}", ts, ts, esc["escalation_id"]))
    db.audit(conn, manager, "VEHICLE_RETURNED_TO_SERVICE", "vehicle", vehicle_id, comment)
    conn.commit()
    return {"ok": True, "message": f"{vehicle_id} returned to service by {manager}."}


def close_incident(conn, incident_id, manager, comment):
    """Manager closes an incident. Safety-relevant incidents cannot be closed while the problem still exists."""
    err = _need_comment(comment)
    if err:
        return {"ok": False, "message": err}
    inc = db.q1(conn, "SELECT * FROM incidents WHERE incident_id=?", (incident_id,))
    if not inc or inc["status"] in ("Resolved", "Closed"):
        return {"ok": False, "message": "Incident not found or already closed."}
    v = fleet_monitor.get_vehicle(conn, inc["vehicle_id"]) if inc["vehicle_id"] else None
    if v:
        if inc["type"] in ("Unsafe Vehicle", "Vehicle Immobilised") and v["status"] in fleet_monitor.LOCKED:
            return {"ok": False, "message": f"Blocked: {v['vehicle_id']} is still {v['status']}. Use 'Return to service' first."}
        if inc["type"] == "Damage Reported" and v["damage_status"] in ("Major", "Disputed"):
            return {"ok": False, "message": f"Blocked: damage is still {v['damage_status']}. Resolve the dispute / repairs first."}
        if inc["type"] == "Damage Reported" and v["damage_status"] == "Minor":
            conn.execute("UPDATE vehicles SET damage_status='Assessed' WHERE vehicle_id=?", (v["vehicle_id"],))
    ts = db.fmt(db.get_now(conn))
    conn.execute("UPDATE incidents SET status='Closed', updated_at=?, resolved_at=?, resolution_notes=? WHERE incident_id=?",
                 (ts, ts, f"Closed by {manager}: {comment}", incident_id))
    for esc in db.q(conn, "SELECT * FROM escalations WHERE incident_id=? AND status IN ('Pending','In Review')", (incident_id,)):
        conn.execute("UPDATE escalations SET status='Resolved', manager_comments=?, updated_at=?, resolved_at=? WHERE escalation_id=?",
                     (f"Incident closed: {comment}", ts, ts, esc["escalation_id"]))
    db.audit(conn, manager, "INCIDENT_CLOSED", "incident", incident_id, comment)
    conn.commit()
    return {"ok": True, "message": f"Incident INC-{incident_id:04d} closed."}
