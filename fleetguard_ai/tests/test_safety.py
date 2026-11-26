"""Safety guarantees: the agent can never override restrictions; managers must authorise."""
import pytest

from database import db
from services import agent, escalation_service as es, fleet_monitor as fm, simulation


def test_agent_cannot_release_unsafe_or_immobilised_vehicle(conn):
    for vid, st in (("V-012", "Unsafe"),):
        with pytest.raises(fm.SafetyBlocked):
            fm.set_vehicle_status(conn, vid, "Available", "agent", "try to release")
    conn.execute("UPDATE vehicles SET status='Immobilised' WHERE vehicle_id='V-006'")
    conn.commit()
    with pytest.raises(fm.SafetyBlocked):
        fm.set_vehicle_status(conn, "V-006", "Available", "agent", "try to release")
    with pytest.raises(fm.SafetyBlocked):
        fm.set_vehicle_status(conn, "V-008", "Available", "agent", "maintenance bypass")   # Under Maintenance


def test_sync_never_releases_blocked_vehicles(conn):
    for _ in range(3):
        fm.sync_statuses(conn)
    assert fm.get_vehicle(conn, "V-012")["status"] == "Unsafe"
    assert fm.get_vehicle(conn, "V-008")["status"] == "Under Maintenance"


def test_agent_runs_leave_safety_restrictions_in_place(conn):
    for i in range(3):
        agent.run_agent(conn, f"r{i}")
    assert fm.get_vehicle(conn, "V-012")["status"] == "Unsafe"
    assert fm.get_vehicle(conn, "V-008")["status"] == "Under Maintenance"


def test_agent_never_resolves_damage_dispute(conn):
    simulation.run_scenario(conn, "damage")
    for i in range(3):
        agent.run_agent(conn, f"again{i}")
    v = db.q1(conn, "SELECT * FROM vehicles WHERE damage_status='Disputed'")
    assert v is not None, "damage dispute must remain until a human resolves it"
    inc = db.q1(conn, "SELECT status FROM incidents WHERE type='Damage Reported' AND vehicle_id=?", (v["vehicle_id"],))
    assert inc["status"] in ("Open", "Escalated")
    assert db.q1(conn, "SELECT status FROM escalations WHERE esc_type='Damage Dispute'")["status"] == "Pending"


def test_agent_never_lifts_immobilisation(conn):
    simulation.run_scenario(conn, "immobilise")
    vid = db.q1(conn, "SELECT vehicle_id FROM vehicles WHERE status='Immobilised'")["vehicle_id"]
    for i in range(3):
        simulation.advance_time(conn, 60)
    assert fm.get_vehicle(conn, vid)["status"] == "Immobilised"


def test_manager_return_to_service_requires_confirmations_and_comment(conn):
    assert not es.return_to_service(conn, "V-012", "Mgr", "", inspection_passed=True)["ok"]       # no comment
    r = es.return_to_service(conn, "V-012", "Mgr", "Brakes replaced")
    assert not r["ok"] and "inspection" in r["message"]                                          # not confirmed
    assert fm.get_vehicle(conn, "V-012")["status"] == "Unsafe"
    ok = es.return_to_service(conn, "V-012", "Mgr", "Brakes replaced and inspected", inspection_passed=True)
    assert ok["ok"]
    assert fm.get_vehicle(conn, "V-012")["status"] in ("Available", "Booked")
    assert db.q(conn, "SELECT 1 FROM audit_logs WHERE event='VEHICLE_RETURNED_TO_SERVICE' AND actor='Mgr'")


def test_overdue_service_blocks_return_until_confirmed(conn):
    agent.run_agent(conn, "x")           # restricts V-014 (service overdue)
    assert fm.get_vehicle(conn, "V-014")["status"] == "Under Maintenance"
    r = es.return_to_service(conn, "V-014", "Mgr", "ready")
    assert not r["ok"] and "service" in r["message"].lower()
    assert es.return_to_service(conn, "V-014", "Mgr", "service done", service_completed=True, inspection_passed=True)["ok"]


def test_manager_approval_workflow_for_policy_exception(conn):
    agent.run_agent(conn, "wf")
    pending = db.q(conn, "SELECT * FROM escalations WHERE esc_type='Reassignment Policy Exception' AND status='Pending'")
    assert pending, "demo data should produce at least one proposal needing approval"
    e = pending[0]
    before = db.q1(conn, "SELECT vehicle_id FROM bookings WHERE booking_id=?", (e["booking_id"],))["vehicle_id"]
    assert not es.approve_reassignment(conn, e["escalation_id"], "Mgr", "")["ok"]                # comment required
    assert db.q1(conn, "SELECT vehicle_id FROM bookings WHERE booking_id=?", (e["booking_id"],))["vehicle_id"] == before
    res = es.approve_reassignment(conn, e["escalation_id"], "Mgr", "Customer agreed by phone")
    assert res["ok"], res["message"]
    after = db.q1(conn, "SELECT vehicle_id FROM bookings WHERE booking_id=?", (e["booking_id"],))["vehicle_id"]
    assert after != before
    done = es.get_escalation(conn, e["escalation_id"])
    assert done["status"] == "Resolved" and done["resolved_at"] and "agreed" in done["manager_comments"]
    assert db.q(conn, "SELECT 1 FROM notifications WHERE booking_id=? AND type='Booking Reassignment'", (e["booking_id"],))
    assert not es.approve_reassignment(conn, e["escalation_id"], "Mgr", "again")["ok"]          # cannot approve twice


def test_manager_rejection_leaves_booking_unchanged(conn):
    agent.run_agent(conn, "rej")
    e = db.q1(conn, "SELECT * FROM escalations WHERE esc_type='Reassignment Policy Exception' AND status='Pending'")
    before = db.q1(conn, "SELECT vehicle_id FROM bookings WHERE booking_id=?", (e["booking_id"],))["vehicle_id"]
    assert es.reject_reassignment(conn, e["escalation_id"], "Mgr", "Customer declined")["ok"]
    assert db.q1(conn, "SELECT vehicle_id FROM bookings WHERE booking_id=?", (e["booking_id"],))["vehicle_id"] == before
    assert es.get_escalation(conn, e["escalation_id"])["status"] == "Rejected"


def test_approval_cannot_bypass_hard_safety_checks(conn):
    agent.run_agent(conn, "bypass")
    e = db.q1(conn, "SELECT * FROM escalations WHERE esc_type='Reassignment Policy Exception' AND status='Pending'")
    import json
    target = json.loads(e["proposal_json"])["vehicle_id"]
    conn.execute("UPDATE vehicles SET status='Unsafe' WHERE vehicle_id=?", (target,))   # becomes unsafe AFTER the proposal
    conn.commit()
    res = es.approve_reassignment(conn, e["escalation_id"], "Mgr", "approve anyway")
    assert not res["ok"] and "NOT applied" in res["message"]
    assert es.get_escalation(conn, e["escalation_id"])["status"] == "Pending"


def test_dispute_resolution_and_incident_close_need_human_and_comment(conn):
    simulation.run_scenario(conn, "damage")
    e = db.q1(conn, "SELECT * FROM escalations WHERE esc_type='Damage Dispute'")
    assert not es.resolve_dispute(conn, e["escalation_id"], "Customer liable", "Mgr", "")["ok"]
    inc_id = e["incident_id"]
    assert not es.close_incident(conn, inc_id, "Mgr", "closing")["ok"], "cannot close while damage is still disputed"
    assert es.resolve_dispute(conn, e["escalation_id"], "Company liable", "Mgr", "Photos show pre-existing scratch")["ok"]
    assert fm.get_vehicle(conn, e["vehicle_id"])["damage_status"] == "Assessed"
    assert fm.get_vehicle(conn, e["vehicle_id"])["status"] == "Under Maintenance"     # still held until released


def test_cannot_close_safety_incident_while_vehicle_locked(conn):
    agent.run_agent(conn, "c")
    inc = db.q1(conn, "SELECT incident_id FROM incidents WHERE type='Unsafe Vehicle' AND vehicle_id='V-012'")
    r = es.close_incident(conn, inc["incident_id"], "Mgr", "just close it")
    assert not r["ok"] and "Unsafe" in r["message"]


def test_no_double_booking_after_heavy_simulation(conn):
    for s in ("overdue", "low_level", "service", "damage", "immobilise"):
        simulation.run_scenario(conn, s)
    for _ in range(4):
        simulation.advance_time(conn, 60)
    rows = db.q(conn, "SELECT * FROM bookings WHERE status IN ('Confirmed','Active')")
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if a["vehicle_id"] == b["vehicle_id"]:
                assert not (a["pickup_at"] < b["expected_return_at"] and b["pickup_at"] < a["expected_return_at"]), (a["booking_id"], b["booking_id"])


def test_notifications_never_claim_delivery(conn):
    agent.run_agent(conn, "n")
    rows = db.q(conn, "SELECT delivery_status FROM notifications")
    assert rows and all("simulated" in r["delivery_status"].lower() and "sent via" not in r["delivery_status"].lower() for r in rows)
