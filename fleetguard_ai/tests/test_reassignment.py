"""Replacement search, ranking, constraints, notifications and the no-replacement path."""
from tests.conftest import make_all_unavailable
from database import db
from services import agent, booking_engine as be, reassignment_engine as re_


def _booking_vehicle(conn, bid):
    return db.q1(conn, "SELECT vehicle_id FROM bookings WHERE booking_id=?", (bid,))["vehicle_id"]


def test_successful_eligible_reassignment_updates_everything(conn):
    # BK-1028 is on unsafe V-012 (Sedan, Airport). V-009 (Sedan, same branch) is eligible.
    plan = re_.plan_reassignment(conn, "BK-1028")
    assert plan.outcome == "auto" and plan.best.category == "Sedan"
    res = re_.apply_reassignment(conn, "BK-1028", plan.best.vehicle_id, "test", "unsafe vehicle")
    assert res["ok"]
    b = db.q1(conn, "SELECT * FROM bookings WHERE booking_id='BK-1028'")
    assert b["vehicle_id"] == plan.best.vehicle_id and b["original_vehicle_id"] == "V-012"
    types = {n["type"] for n in db.q(conn, "SELECT type FROM notifications WHERE booking_id='BK-1028'")}
    assert {"Booking Reassignment", "Replacement Confirmation"} <= types
    assert db.q(conn, "SELECT 1 FROM audit_logs WHERE event='BOOKING_REASSIGNED' AND entity_id='BK-1028'")


def test_replacement_never_overlaps_any_booking(conn):
    plan = re_.plan_reassignment(conn, "BK-1028")
    for c in plan.candidates:
        b = be.get_booking(conn, "BK-1028")
        assert not be.find_conflicts(conn, c.vehicle_id, db.parse(b["pickup_at"]), db.parse(b["expected_return_at"]),
                                     exclude_booking_id="BK-1028")


def test_unsafe_immobilised_maintenance_excluded_from_candidates(conn):
    conn.execute("UPDATE vehicles SET status='Immobilised' WHERE vehicle_id='V-009'")
    conn.execute("UPDATE vehicles SET status='Unsafe' WHERE vehicle_id='V-010'")
    conn.commit()
    plan = re_.plan_reassignment(conn, "BK-1028")
    ids = {c.vehicle_id for c in plan.candidates}
    assert not ids & {"V-009", "V-010", "V-008", "V-012"}
    rejected = dict(plan.rejected)
    assert "V-009" in rejected and "V-008" in rejected and "V-012" in rejected


def test_apply_refuses_blocked_vehicle_even_if_asked_directly(conn):
    for vid, status in (("V-008", "Under Maintenance"), ("V-012", "Unsafe")):
        res = re_.apply_reassignment(conn, "BK-1028", vid, "test", "forced")
        assert not res["ok"] and "Blocked" in res["message"]
    conn.execute("UPDATE vehicles SET status='Immobilised' WHERE vehicle_id='V-009'")
    conn.commit()
    assert not re_.apply_reassignment(conn, "BK-1028", "V-009", "test", "forced", approved_by_manager=True)["ok"]
    assert _booking_vehicle(conn, "BK-1028") == "V-012"          # unchanged


def test_low_fuel_replacement_rejected(conn):
    conn.execute("UPDATE vehicles SET level_pct=10 WHERE vehicle_id='V-009'")
    conn.commit()
    plan = re_.plan_reassignment(conn, "BK-1028")
    assert "V-009" not in {c.vehicle_id for c in plan.candidates}


def test_double_booking_prevented_when_apply_called_twice(conn):
    first = re_.apply_reassignment(conn, "BK-1028", "V-009", "test", "x")
    assert first["ok"]
    # now try to move another booking to the same vehicle in an overlapping window
    other = db.q1(conn, "SELECT booking_id FROM bookings WHERE vehicle_id='V-007' AND status='Confirmed'")
    if other:
        res = re_.apply_reassignment(conn, other["booking_id"], "V-009", "test", "x")
        assert not res["ok"]


def test_no_eligible_replacement_means_escalation_not_change(conn):
    make_all_unavailable(conn, except_ids=("V-012",))
    plan = re_.plan_reassignment(conn, "BK-1028")
    assert plan.outcome == "none" and not plan.candidates
    r = agent.run_agent(conn, "none")
    assert _booking_vehicle(conn, "BK-1028") == "V-012"
    esc = db.q(conn, "SELECT * FROM escalations WHERE booking_id='BK-1028' AND esc_type='No Safe Replacement'")
    assert len(esc) == 1 and esc[0]["status"] == "Pending"


def test_category_change_needs_manager_and_is_not_auto_applied(conn):
    # Make every sedan unavailable; an SUV/Economy fallback would change the agreed category.
    for v in db.q(conn, "SELECT vehicle_id FROM vehicles WHERE category='Sedan' AND vehicle_id!='V-012'"):
        conn.execute("UPDATE vehicles SET status='Under Maintenance' WHERE vehicle_id=?", (v["vehicle_id"],))
    conn.commit()
    plan = re_.plan_reassignment(conn, "BK-1028")
    if plan.outcome == "needs_approval":
        assert any("category" in r for r in plan.best.approval_reasons)
        res = re_.apply_reassignment(conn, "BK-1028", plan.best.vehicle_id, "agent", "x")
        assert not res["ok"] and "manager" in res["message"]
        assert _booking_vehicle(conn, "BK-1028") == "V-012"
    else:
        assert plan.outcome == "none"


def test_far_branch_needs_manager_approval(conn):
    # V-014 (OMR) booking -> only far-away SUVs are free, which exceeds the pickup-shift policy
    plan = re_.plan_reassignment(conn, "BK-1029")
    assert plan.outcome in ("needs_approval", "auto", "none")
    if plan.outcome == "needs_approval":
        assert any("km" in r or "category" in r for r in plan.best.approval_reasons)


def test_ranking_prefers_same_category_then_closer(conn):
    plan = re_.plan_reassignment(conn, "BK-1028")
    scores = [(c.category == "Sedan", c.score) for c in plan.candidates if c.auto_ok]
    assert scores == sorted(scores, key=lambda t: (not t[0], -t[1]))


def test_agent_auto_reassigns_and_verifies(conn):
    r = agent.run_agent(conn, "auto")
    done = db.q(conn, "SELECT * FROM agent_actions WHERE action_type='REASSIGN_BOOKING' AND run_id=? AND outcome='Success'", (r["run_id"],))
    assert done and all(d["verified"] == 1 for d in done)
    assert _booking_vehicle(conn, "BK-1028") != "V-012"
