"""Incident detection, risk scoring, duplicate prevention and escalation creation."""
from database import db
from services import agent, incident_engine as ie, risk_engine, simulation


def _types(conn):
    return {(c.type, c.vehicle_id) for c in ie.detect_all(conn)}


def test_overdue_detected_with_severity_and_booking_impact(conn):
    found = [c for c in ie.detect_overdue(conn, db.get_now(conn)) if c.vehicle_id == "V-005"]
    assert len(found) == 1
    c = ie.score_candidate(found[0])
    assert c.overdue_minutes >= 200 and c.severity in ("Medium", "High")
    assert c.affected_bookings, "the next booking on V-005 must be flagged as affected"


def test_on_time_rental_is_not_overdue(conn):
    assert all(c.vehicle_id != "V-003" for c in ie.detect_overdue(conn, db.get_now(conn)))


def test_low_fuel_and_low_battery_detected(conn):
    found = {c.vehicle_id: ie.score_candidate(c) for c in ie.detect_low_level(conn, db.get_now(conn))}
    assert found["V-004"].severity in ("High", "Critical")      # 7% petrol -> critical level
    assert "V-020" in found                                      # 12% EV battery
    assert "V-001" not in found                                  # healthy


def test_low_level_threshold_is_configurable(conn):
    import config
    config.CFG["low_level_pct"] = 50
    try:
        ids = {c.vehicle_id for c in ie.detect_low_level(conn, db.get_now(conn))}
        assert "V-011" in ids                                    # 49% is below the raised threshold
        assert "V-003" not in ids                                # 55% is not
    finally:
        config.CFG["low_level_pct"] = 20


def test_service_overdue_detected(conn):
    found = {c.vehicle_id for c in ie.detect_service_overdue(conn, db.get_now(conn))}
    assert found == {"V-014"}


def test_unsafe_vehicle_detected_and_needs_human(conn):
    c = [x for x in ie.detect_unsafe(conn, db.get_now(conn)) if x.vehicle_id == "V-012"]
    assert c and c[0].requires_human and c[0].safety_flag


def test_risk_score_is_transparent_and_bounded():
    low = risk_engine.score_incident("Low")
    assert low["score"] == 10 and low["severity"] == "Low"
    worst = risk_engine.score_incident("Critical", True, True, 99999, 10, 0.5)
    assert worst["score"] == 100 and worst["severity"] == "Critical"
    # severity can be raised by the score but never lowered
    assert risk_engine.score_incident("High")["severity"] == "High"
    mid = risk_engine.score_incident("Medium", safety_flag=True, affected_bookings=2, soonest_pickup_h=1)
    assert risk_engine.SEVERITY_POINTS["Medium"] + 20 + 12 + 5 == mid["score"]


def test_duplicate_incidents_not_created_on_repeated_runs(conn):
    agent.run_agent(conn, "t1")
    n1 = conn.execute("SELECT COUNT(*) n FROM incidents").fetchone()["n"]
    e1 = conn.execute("SELECT COUNT(*) n FROM escalations").fetchone()["n"]
    notes1 = conn.execute("SELECT COUNT(*) n FROM notifications").fetchone()["n"]
    for i in range(3):
        r = agent.run_agent(conn, f"repeat{i}")
        assert r["new_incidents"] == 0 and r["completed"] == 0 and r["failures"] == 0
    assert conn.execute("SELECT COUNT(*) n FROM incidents").fetchone()["n"] == n1
    assert conn.execute("SELECT COUNT(*) n FROM escalations").fetchone()["n"] == e1
    assert conn.execute("SELECT COUNT(*) n FROM notifications").fetchone()["n"] == notes1


def test_repeated_scenario_clicks_do_not_duplicate(conn):
    first = simulation.run_scenario(conn, "damage")
    assert first["ok"]
    count = conn.execute("SELECT COUNT(*) n FROM incidents WHERE type='Damage Reported'").fetchone()["n"]
    second = simulation.run_scenario(conn, "damage")
    assert not second["ok"] and "already active" in second["message"]
    assert conn.execute("SELECT COUNT(*) n FROM incidents WHERE type='Damage Reported'").fetchone()["n"] == count


def test_damage_dispute_creates_manager_escalation(conn):
    res = simulation.run_scenario(conn, "damage")
    assert res["ok"]
    esc = db.q(conn, "SELECT * FROM escalations WHERE esc_type='Damage Dispute'")
    assert len(esc) == 1
    e = esc[0]
    assert e["status"] == "Pending" and e["assigned_manager"] and e["evidence"] and e["recommended_action"]
    assert e["vehicle_id"] and e["severity"] and e["risk_score"] > 0


def test_immobilisation_creates_escalation(conn):
    assert simulation.run_scenario(conn, "immobilise")["ok"]
    assert db.q(conn, "SELECT 1 FROM escalations WHERE esc_type='Vehicle Immobilisation' AND status='Pending'")


def test_every_agent_run_is_audited_and_counted(conn):
    r = agent.run_agent(conn, "audit")
    run = agent.latest_run(conn)
    assert run["vehicles_monitored"] == 24 and run["incidents_detected"] == r["incidents_detected"] > 0
    assert conn.execute("SELECT COUNT(*) n FROM audit_logs WHERE event='RUN_COMPLETED'").fetchone()["n"] == 1
    assert conn.execute("SELECT COUNT(*) n FROM agent_actions WHERE run_id=?", (run["run_id"],)).fetchone()["n"] > 0


def test_empty_database_is_handled(empty_conn):
    r = agent.run_agent(empty_conn, "empty")
    assert r["failures"] == 0 and r["incidents_detected"] == 0
