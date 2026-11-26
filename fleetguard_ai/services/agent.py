"""
FleetGuard agent: Observe -> Analyze -> Decide -> Act -> Verify.

    OBSERVE  sync vehicle statuses from bookings/telemetry, read the current state
    ANALYZE  incident engine detects problems, risk engine scores them
    DECIDE   deterministic rules pick an action for each incident (rule ids below)
    ACT      execute ONLY actions the agent is authorised to do; otherwise escalate
    VERIFY   re-read the database to confirm each action really had the intended effect

AUTHORITY (hard-coded, not configurable, never delegated to an LLM):
    The agent MAY   : create/update incidents, notify customers (simulated), restrict a vehicle
                      (Under Maintenance / Unsafe), reassign a booking to a replacement that passes
                      EVERY hard and policy check, and create manager escalations.
    The agent may NOT: resolve a damage dispute, lift an immobilisation, return a restricted
                      vehicle to service, approve a policy exception, or reassign to an unsafe,
                      immobilised or maintenance vehicle.  (see escalation_service / fleet_monitor)

RULE IDS
    R-OVD-1  overdue rental: warn customers whose pickup is threatened; recommend contacting renter
    R-OVD-2  overdue >= 12h: escalate for manager review
    R-LOW-1  low fuel/battery: recommend refuel/charge task (booking protection is R-RSK-*)
    R-SVC-1  service overdue: withhold unrented vehicle from service (restrict)
    R-SVC-2  service overdue on a rented vehicle: recommend, cannot restrict mid-rental
    R-SAF-1  unsafe vehicle: lock out + escalate to safety manager
    R-IMM-1  immobilised vehicle: escalate (never auto-release)
    R-DMG-1  disputed damage: hold vehicle + escalate to customer-disputes manager
    R-DMG-2  major damage: hold vehicle + safety escalation
    R-DMG-3  minor damage: record + recommend inspection
    R-RSK-1  booking at risk / conflict: auto-reassign when a replacement passes ALL checks
    R-RSK-2  best replacement needs a policy exception: propose + escalate
    R-RSK-3  no safe replacement: escalate
"""
import json
import traceback

import config
from database import db
from services import (escalation_service, fleet_monitor, incident_engine as ie,
                      notification_service, reassignment_engine, summarizer)

# Handlers that may change bookings run first, so notifications reflect the final state.
PHASE_1 = (ie.T_AT_RISK, ie.T_CONFLICT)


# --------------------------------------------------------------------------
# Recording helpers
# --------------------------------------------------------------------------
def _record(conn, run_id, incident_id, action_type, target, rule_id, reasoning, outcome,
            requires_approval=False, details="", verified=None, note=""):
    cur = conn.execute(
        """INSERT INTO agent_actions(run_id, incident_id, action_type, target, rule_id, reasoning, requires_approval,
               outcome, details, verified, verification_note, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (run_id, incident_id, action_type, target, rule_id, reasoning, 1 if requires_approval else 0, outcome,
         details, None if verified is None else (1 if verified else 0), note, db.fmt(db.get_now(conn))),
    )
    db.audit(conn, "agent", f"ACTION_{action_type}", "incident", incident_id,
             f"{outcome}: {target or ''} ({rule_id}) {details}")
    return cur.lastrowid


def _already_done(conn, incident_id, action_type, target=None):
    sql = "SELECT 1 FROM agent_actions WHERE incident_id=? AND action_type=?"
    params = [incident_id, action_type]
    if target is not None:
        sql += " AND target=?"
        params.append(target)
    return conn.execute(sql, params).fetchone() is not None


def _has_escalation(conn, incident_id, esc_type=None):
    sql, params = "SELECT 1 FROM escalations WHERE incident_id=?", [incident_id]
    if esc_type:
        sql += " AND esc_type=?"
        params.append(esc_type)
    return conn.execute(sql, params).fetchone() is not None


def _resolve_incident(conn, incident_id, note):
    ts = db.fmt(db.get_now(conn))
    conn.execute("UPDATE incidents SET status='Resolved', updated_at=?, resolved_at=?, resolution_notes=? WHERE incident_id=?",
                 (ts, ts, note, incident_id))
    db.audit(conn, "agent", "INCIDENT_RESOLVED", "incident", incident_id, note)


# --------------------------------------------------------------------------
# Incident persistence (duplicate prevention lives here)
# --------------------------------------------------------------------------
def _upsert_incident(conn, c, now):
    """
    Create the incident, or update the existing open one with the same dedupe_key.
    Returns (incident_id, created). Returns (id, False) and does nothing when a MANAGER
    already closed an incident for the same situation.
    """
    details = {"affected_bookings": c.affected_bookings, "breakdown": c.breakdown,
               "soonest_pickup_h": c.soonest_pickup_h, **c.details}
    inc_view = {"type": c.type, "severity": c.severity, "risk_score": c.score,
                "description": c.description, "affected_bookings": c.affected_bookings}
    summary, _src = summarizer.incident_summary(inc_view)
    ts = db.fmt(now)
    existing = db.q1(conn, "SELECT incident_id FROM incidents WHERE dedupe_key=? AND status IN ('Open','Escalated') "
                           "ORDER BY incident_id DESC", (c.dedupe_key,))
    if existing:
        conn.execute(
            """UPDATE incidents SET severity=?, risk_score=?, description=?, summary=?, details_json=?, updated_at=?
               WHERE incident_id=?""",
            (c.severity, c.score, c.description, summary, json.dumps(details), ts, existing["incident_id"]))
        return existing["incident_id"], False
    closed = db.q1(conn, "SELECT incident_id FROM incidents WHERE dedupe_key=? AND status='Closed' "
                         "ORDER BY incident_id DESC", (c.dedupe_key,))
    if closed:
        return closed["incident_id"], False
    cur = conn.execute(
        """INSERT INTO incidents(type, severity, risk_score, vehicle_id, booking_id, description, summary, status,
               dedupe_key, details_json, requires_human, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,'Open',?,?,?,?,?)""",
        (c.type, c.severity, c.score, c.vehicle_id, c.booking_id, c.description, summary, c.dedupe_key,
         json.dumps(details), 1 if c.requires_human else 0, ts, ts))
    db.audit(conn, "agent", "INCIDENT_CREATED", "incident", cur.lastrowid,
             f"{c.type} [{c.severity}, risk {c.score}] {c.description}")
    return cur.lastrowid, True


def _resolve_cleared(conn, current_keys, now):
    """Auto-resolve open incidents whose condition has disappeared (human-only types are left to managers)."""
    resolved = 0
    for inc in db.q(conn, "SELECT incident_id, dedupe_key, requires_human FROM incidents WHERE status IN ('Open','Escalated')"):
        if inc["requires_human"] or inc["dedupe_key"] in current_keys:
            continue
        _resolve_incident(conn, inc["incident_id"], "Condition cleared - confirmed by agent re-check.")
        conn.execute("UPDATE escalations SET status='Resolved', manager_comments=COALESCE(manager_comments,'') || "
                     "'Auto-closed: underlying condition cleared.', resolved_at=?, updated_at=? "
                     "WHERE incident_id=? AND status IN ('Pending','In Review')",
                     (db.fmt(now), db.fmt(now), inc["incident_id"]))
        resolved += 1
    return resolved


# --------------------------------------------------------------------------
# Decision handlers - each returns a list of result dicts for the run summary
# --------------------------------------------------------------------------
class Ctx:
    def __init__(self, conn, run_id, now):
        self.conn, self.run_id, self.now = conn, run_id, now
        self.completed = self.pending = self.blocked = 0
        self.log = []   # human-readable decisions for the UI


def _count(ctx, outcome):
    if outcome == "Success":
        ctx.completed += 1
    elif outcome.startswith("Awaiting"):
        ctx.pending += 1
    elif outcome == "Blocked":
        ctx.blocked += 1


def _act(ctx, inc_id, action_type, target, rule, reasoning, outcome, **kw):
    _record(ctx.conn, ctx.run_id, inc_id, action_type, target, rule, reasoning, outcome, **kw)
    _count(ctx, outcome)
    ctx.log.append(f"[{rule}] {action_type} {target or ''} -> {outcome}")


def _escalate(ctx, inc_id, c, esc_type, rule, reasoning, proposal=None, recommended=None):
    esc_id, created = escalation_service.create_escalation(
        ctx.conn, inc_id, esc_type, c.description, c.severity, c.score, c.vehicle_id, c.booking_id,
        proposal, recommended)
    if created:
        ok = escalation_service.get_escalation(ctx.conn, esc_id) is not None   # VERIFY
        _act(ctx, inc_id, "ESCALATE_TO_MANAGER", f"ESC-{esc_id:03d} ({esc_type})", rule, reasoning,
             "Awaiting manager decision", requires_approval=True,
             details=f"Assigned to {config.MANAGERS[config.ESCALATION_OWNER.get(esc_type, 'ops')]}",
             verified=ok, note="Escalation row exists." if ok else "Escalation missing!")
    return esc_id, created


def _reassign_booking(ctx, inc_id, c, booking_id):
    """The reassignment decision for one booking (rules R-RSK-1/2/3)."""
    conn = ctx.conn
    plan = reassignment_engine.plan_reassignment(conn, booking_id, ctx.now)
    reasoning = reassignment_engine.plan_reasoning(plan)
    if plan.outcome == "auto":
        res = reassignment_engine.apply_reassignment(
            conn, booking_id, plan.best.vehicle_id, "agent",
            f"Original vehicle {plan.original_vehicle_id} unavailable ({c.type.lower()})")
        if res["ok"]:
            b = db.q1(conn, "SELECT vehicle_id FROM bookings WHERE booking_id=?", (booking_id,))
            n = conn.execute("SELECT COUNT(*) AS n FROM notifications WHERE booking_id=? AND dedupe_key LIKE 'REASSIGN:%'",
                             (booking_id,)).fetchone()["n"]
            verified = b["vehicle_id"] == plan.best.vehicle_id and n >= 1 and not \
                reassignment_engine.booking_engine.find_conflicts(conn, plan.best.vehicle_id,
                    db.parse(db.q1(conn, "SELECT pickup_at FROM bookings WHERE booking_id=?", (booking_id,))["pickup_at"]),
                    db.parse(db.q1(conn, "SELECT expected_return_at FROM bookings WHERE booking_id=?", (booking_id,))["expected_return_at"]),
                    exclude_booking_id=booking_id, now=ctx.now)
            _act(ctx, inc_id, "REASSIGN_BOOKING", f"{booking_id}: {plan.original_vehicle_id} -> {plan.best.vehicle_id}",
                 "R-RSK-1", reasoning, "Success", details=res["message"], verified=verified,
                 note="Booking now on replacement, no overlaps, customer notified (simulated)." if verified
                 else "Verification FAILED - review manually.")
            return "reassigned"
        _act(ctx, inc_id, "REASSIGN_BOOKING", booking_id, "R-RSK-1", reasoning, "Blocked", details=res["message"])
        return "blocked"
    if plan.outcome == "needs_approval":
        proposal = {"booking_id": booking_id, "vehicle_id": plan.best.vehicle_id,
                    "approval_reasons": plan.best.approval_reasons, "plan": plan.to_dict()}
        esc_id, created = _escalate(ctx, inc_id, c, "Reassignment Policy Exception", "R-RSK-2", reasoning, proposal,
                                    f"Approve moving {booking_id} to {plan.best.vehicle_id} "
                                    f"({'; '.join(plan.best.approval_reasons)}), or reject / choose another vehicle.")
        if created:
            _record(conn, ctx.run_id, inc_id, "PROPOSE_REASSIGNMENT", f"{booking_id} -> {plan.best.vehicle_id}",
                    "R-RSK-2", reasoning, "Awaiting manager approval", True,
                    "Proposal stored; nothing changed until a manager approves.", True, "Booking unchanged (verified).")
        return "needs_approval"
    # No safe replacement
    esc_id, created = _escalate(ctx, inc_id, c, "No Safe Replacement", "R-RSK-3", reasoning, None,
                                f"No vehicle passes all checks for {booking_id}. Contact the customer or cancel with notice.")
    return "none"


def handle_booking_problem(ctx, inc_id, c, new):
    conn = ctx.conn
    if _has_escalation(conn, inc_id):
        return                                   # already with a manager - don't repeat
    bid = c.booking_id
    b = db.q1(conn, "SELECT status, vehicle_id FROM bookings WHERE booking_id=?", (bid,))
    if not b or b["status"] != "Confirmed":
        return
    result = _reassign_booking(ctx, inc_id, c, bid)
    if result == "reassigned":
        _resolve_incident(conn, inc_id, "Booking moved to a safe replacement vehicle; customer notified (simulated).")


def handle_overdue(ctx, inc_id, c, new):
    conn = ctx.conn
    notified = 0
    for bid in c.affected_bookings:
        b = db.q1(conn, "SELECT vehicle_id, status FROM bookings WHERE booking_id=?", (bid,))
        if not b or b["status"] != "Confirmed" or b["vehicle_id"] != c.vehicle_id:
            continue                              # already moved to another vehicle
        nid = notification_service.create_notification(
            conn, bid, "Delayed Return", f"Previous rental {c.booking_id} on {c.vehicle_id} is overdue",
            f"DELAY:{bid}:{c.booking_id}")
        if nid:
            ok = conn.execute("SELECT 1 FROM notifications WHERE notification_id=?", (nid,)).fetchone() is not None
            _act(ctx, inc_id, "NOTIFY_CUSTOMER", f"{bid} (Delayed Return)", "R-OVD-1",
                 f"{c.vehicle_id} is overdue and booking {bid} starts in {c.soonest_pickup_h:.1f}h.",
                 "Success", details="In-app notification logged (simulated, not sent).", verified=ok,
                 note="Notification row exists." if ok else "Missing!")
            notified += 1
    if not _already_done(conn, inc_id, "RECOMMEND_CONTACT_RENTER"):
        _act(ctx, inc_id, "RECOMMEND_CONTACT_RENTER", c.booking_id, "R-OVD-1",
             f"{c.booking_id} is {c.overdue_minutes} min late; contact {c.details.get('customer')}.",
             "Recommended", details=summarizer.recommendation(ie.T_OVERDUE))
    if c.overdue_minutes >= 720:
        _escalate(ctx, inc_id, c, "Critical Incident Review", "R-OVD-2",
                  f"Rental is {c.overdue_minutes // 60}h overdue (>= 12h) - possible loss of vehicle.")


def handle_low_level(ctx, inc_id, c, new):
    if not _already_done(ctx.conn, inc_id, "RECOMMEND_REFUEL"):
        _act(ctx, inc_id, "RECOMMEND_REFUEL", c.vehicle_id, "R-LOW-1",
             f"Level {c.details['level_pct']:.0f}% is below the {config.CFG['low_level_pct']}% threshold.",
             "Recommended", details=summarizer.recommendation(ie.T_LOW))
    if c.severity == "Critical":
        _escalate(ctx, inc_id, c, "Critical Incident Review", "R-LOW-1",
                  "Rented vehicle has almost no fuel/charge left.")


def handle_service(ctx, inc_id, c, new):
    conn = ctx.conn
    v = fleet_monitor.get_vehicle(conn, c.vehicle_id)
    if v["status"] in ("Available", "Booked"):
        try:
            changed = fleet_monitor.set_vehicle_status(conn, c.vehicle_id, "Under Maintenance", "agent",
                                                       "Service overdue - withheld from rental (R-SVC-1).")
            ok = fleet_monitor.get_vehicle(conn, c.vehicle_id)["status"] == "Under Maintenance"
            if changed:
                _act(ctx, inc_id, "RESTRICT_VEHICLE", c.vehicle_id, "R-SVC-1",
                     "Vehicle is not on rental, so it can be withheld safely.", "Success",
                     details="Status -> Under Maintenance. Only a manager can return it to service.",
                     verified=ok, note="Status re-read from DB." if ok else "Status not changed!")
        except fleet_monitor.SafetyBlocked as exc:
            _act(ctx, inc_id, "RESTRICT_VEHICLE", c.vehicle_id, "R-SVC-1", str(exc), "Blocked")
    elif v["status"] in ("On Rental", "Overdue") and not _already_done(conn, inc_id, "RECOMMEND_SERVICE"):
        _act(ctx, inc_id, "RECOMMEND_SERVICE", c.vehicle_id, "R-SVC-2",
             "Vehicle is currently rented; it cannot be restricted mid-rental.", "Recommended",
             details="Withhold it from further bookings and service it right after return.")


def handle_unsafe(ctx, inc_id, c, new):
    conn = ctx.conn
    v = fleet_monitor.get_vehicle(conn, c.vehicle_id)
    if v["status"] != "Unsafe":
        try:
            fleet_monitor.set_vehicle_status(conn, c.vehicle_id, "Unsafe", "agent",
                                             "Failed safety inspection - locked out of service (R-SAF-1).")
            ok = fleet_monitor.get_vehicle(conn, c.vehicle_id)["status"] == "Unsafe"
            _act(ctx, inc_id, "RESTRICT_VEHICLE", c.vehicle_id, "R-SAF-1", "Deterministic safety rule.", "Success",
                 details="Status -> Unsafe", verified=ok, note="Status re-read from DB.")
        except fleet_monitor.SafetyBlocked as exc:
            _act(ctx, inc_id, "RESTRICT_VEHICLE", c.vehicle_id, "R-SAF-1", str(exc), "Blocked")
    _escalate(ctx, inc_id, c, "Critical Safety Incident", "R-SAF-1",
              "Unsafe vehicles can only be released by a manager (never automatically).")


def handle_immobilised(ctx, inc_id, c, new):
    _escalate(ctx, inc_id, c, "Vehicle Immobilisation", "R-IMM-1",
              "An immobilisation can only be reviewed and lifted by a manager.")


def handle_damage(ctx, inc_id, c, new):
    conn = ctx.conn
    d = c.details["damage_status"]
    v = fleet_monitor.get_vehicle(conn, c.vehicle_id)
    if d in ("Major", "Disputed") and v["status"] in ("Available", "Booked"):
        try:
            fleet_monitor.set_vehicle_status(conn, c.vehicle_id, "Under Maintenance", "agent",
                                             f"{d} damage - held for inspection (R-DMG).")
            ok = fleet_monitor.get_vehicle(conn, c.vehicle_id)["status"] == "Under Maintenance"
            _act(ctx, inc_id, "RESTRICT_VEHICLE", c.vehicle_id, "R-DMG-1" if d == "Disputed" else "R-DMG-2",
                 f"{d} damage must be inspected before the vehicle can be rented again.", "Success",
                 details="Status -> Under Maintenance", verified=ok, note="Status re-read from DB.")
        except fleet_monitor.SafetyBlocked as exc:
            _act(ctx, inc_id, "RESTRICT_VEHICLE", c.vehicle_id, "R-DMG", str(exc), "Blocked")
    if d == "Disputed":
        _escalate(ctx, inc_id, c, "Damage Dispute", "R-DMG-1",
                  "Damage disputes are never resolved automatically.")
    elif d == "Major":
        _escalate(ctx, inc_id, c, "Critical Safety Incident", "R-DMG-2", "Major damage may affect safety.")
    elif not _already_done(conn, inc_id, "RECOMMEND_INSPECTION"):
        _act(ctx, inc_id, "RECOMMEND_INSPECTION", c.vehicle_id, "R-DMG-3",
             "Minor damage recorded at return.", "Recommended", details=summarizer.recommendation(ie.T_DAMAGE))


HANDLERS = {
    ie.T_AT_RISK: handle_booking_problem, ie.T_CONFLICT: handle_booking_problem,
    ie.T_OVERDUE: handle_overdue, ie.T_LOW: handle_low_level, ie.T_SERVICE: handle_service,
    ie.T_UNSAFE: handle_unsafe, ie.T_IMMOBILISED: handle_immobilised, ie.T_DAMAGE: handle_damage,
}


# --------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------
def run_agent(conn, trigger="manual"):
    """One full Observe -> Analyze -> Decide -> Act -> Verify cycle. Returns a result dict for the UI."""
    now = db.get_now(conn)
    run_id = conn.execute("INSERT INTO agent_runs(started_at, trigger) VALUES (?,?)", (db.fmt(now), trigger)).lastrowid
    conn.commit()
    ctx = Ctx(conn, run_id, now)
    failures, new_incidents, errors = 0, 0, []
    steps = {}

    try:
        # 1. OBSERVE
        fleet_monitor.sync_statuses(conn, now)
        vehicles = fleet_monitor.list_vehicles(conn)
        n_book = conn.execute("SELECT COUNT(*) AS n FROM bookings WHERE status IN ('Confirmed','Active')").fetchone()["n"]
        steps["Observe"] = f"Read {len(vehicles)} vehicles and {n_book} live bookings at sim-time {db.fmt(now)}."

        # 2. ANALYZE
        candidates = ie.detect_all(conn, now)
        steps["Analyze"] = (f"{len(candidates)} active situation(s) detected; highest risk "
                            f"{candidates[0].score:.0f}/100 ({candidates[0].type})." if candidates else "No incidents detected.")

        # Persist incidents (dedupe)
        ids = {}
        for c in candidates:
            inc_id, created = _upsert_incident(conn, c, now)
            ids[c.dedupe_key] = inc_id
            new_incidents += 1 if created else 0
        conn.commit()

        # 3+4. DECIDE and ACT (booking-changing handlers first, then highest risk first)
        ordered = sorted(candidates, key=lambda c: (c.type not in PHASE_1, -c.score))
        for c in ordered:
            handler = HANDLERS.get(c.type)
            if not handler:
                continue
            try:
                handler(ctx, ids[c.dedupe_key], c, c.dedupe_key in ids)
                conn.commit()
            except Exception as exc:                          # one bad incident must not stop the run
                conn.rollback()
                failures += 1
                errors.append(f"{c.dedupe_key}: {type(exc).__name__}: {exc}")
                _record(conn, run_id, ids.get(c.dedupe_key), "AGENT_ERROR", c.dedupe_key, "-", traceback.format_exc(limit=2),
                        "Failed", details=str(exc))
                conn.commit()
        steps["Decide"] = f"Applied rules to {len(ordered)} incident(s): " + (", ".join(sorted({l.split(']')[0][1:] for l in ctx.log})) or "none needed") + "."
        steps["Act"] = f"{ctx.completed} action(s) completed, {ctx.pending} awaiting manager, {ctx.blocked} blocked, {failures} failed."

        # 5. VERIFY - re-detect, then close incidents whose condition is gone
        fleet_monitor.sync_statuses(conn, now)
        after = ie.detect_all(conn, now)
        resolved = _resolve_cleared(conn, {c.dedupe_key for c in after}, now)
        steps["Verify"] = (f"Re-checked fleet: {len(after)} situation(s) remain, {resolved} incident(s) auto-resolved "
                           f"because the condition cleared.")
        db.audit(conn, "agent", "RUN_COMPLETED", "agent_run", run_id, " | ".join(steps.values()))
        summary = " ".join(steps.values())
    except Exception as exc:
        conn.rollback()
        failures += 1
        errors.append(f"{type(exc).__name__}: {exc}")
        summary = f"Run failed: {exc}"
        steps["Error"] = summary

    conn.execute(
        """UPDATE agent_runs SET finished_at=?, vehicles_monitored=?, incidents_detected=?, new_incidents=?,
               actions_completed=?, actions_pending=?, actions_blocked=?, failures=?, summary=? WHERE run_id=?""",
        (db.fmt(db.get_now(conn)), len(fleet_monitor.list_vehicles(conn)), len(locals().get("candidates", [])),
         new_incidents, ctx.completed, ctx.pending, ctx.blocked, failures, summary, run_id))
    conn.commit()
    return {"run_id": run_id, "steps": steps, "log": ctx.log, "errors": errors, "new_incidents": new_incidents,
            "incidents_detected": len(locals().get("candidates", [])), "completed": ctx.completed,
            "pending": ctx.pending, "blocked": ctx.blocked, "failures": failures}


def latest_run(conn):
    return db.q1(conn, "SELECT * FROM agent_runs ORDER BY run_id DESC LIMIT 1")
