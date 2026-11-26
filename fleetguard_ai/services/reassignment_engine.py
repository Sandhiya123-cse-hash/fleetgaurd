"""
Reassignment engine: find a safe replacement vehicle for an affected booking.

TWO KINDS OF CHECKS
  HARD checks (never overridable - not by the agent, not by a manager):
      * not the original vehicle
      * not Unsafe / Immobilised / Under Maintenance, no failed inspection,
        no unresolved major/disputed damage, service not overdue
      * enough fuel/battery for a handover (config: min_assign_level_pct)
      * free for the ENTIRE booking period (incl. turnaround buffer) -> no double-booking
  POLICY checks (agent must ask a manager if any fails):
      * replacement is a different category (price / agreement changes)
      * replacement's home branch is farther than `max_auto_pickup_shift_km` from the pickup branch

RANKING SCORE (0-100, higher = better):
      category match   50 (same category)   or 20 (different)
    + distance         max(0, 30 - 1.5 * km)           closer to the pickup branch is better
    + availability     min(10, free_hours_before_pickup / 2.4)   more slack = better
    + charge/fuel      min(10, (level - minimum) / 6)
"""
import math
from dataclasses import dataclass, field, asdict

import config
from database import db
from services import booking_engine, fleet_monitor, notification_service


# --------------------------------------------------------------------------
# Distance
# --------------------------------------------------------------------------
def haversine_km(a, b):
    """Great-circle distance between two (lat, lon) points in km."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(d))


def branch_distance_km(branch_a, branch_b):
    if branch_a == branch_b:
        return 0.0
    return haversine_km(config.BRANCHES[branch_a], config.BRANCHES[branch_b])


# --------------------------------------------------------------------------
# Data classes
# --------------------------------------------------------------------------
@dataclass
class Candidate:
    vehicle_id: str
    model: str
    category: str
    branch: str
    level_pct: float
    distance_km: float
    score: float
    approval_reasons: list = field(default_factory=list)

    @property
    def auto_ok(self):
        return not self.approval_reasons


@dataclass
class ReassignmentPlan:
    booking_id: str
    original_vehicle_id: str
    outcome: str                       # 'auto' | 'needs_approval' | 'none'
    best: Candidate = None
    candidates: list = field(default_factory=list)
    rejected: list = field(default_factory=list)   # [(vehicle_id, [reasons])]
    reason: str = ""

    def to_dict(self):
        return {
            "booking_id": self.booking_id, "original_vehicle_id": self.original_vehicle_id,
            "outcome": self.outcome, "reason": self.reason,
            "best": asdict(self.best) if self.best else None,
            "candidates": [asdict(c) for c in self.candidates],
            "rejected": [{"vehicle_id": v, "reasons": r} for v, r in self.rejected],
        }


# --------------------------------------------------------------------------
# Evaluation of ONE vehicle for ONE booking
# --------------------------------------------------------------------------
def evaluate_vehicle(conn, vehicle, booking, now):
    """Return (hard_reasons, approval_reasons, candidate_info) for this vehicle."""
    hard, approval = [], []
    vid = vehicle["vehicle_id"]
    pickup = db.parse(booking["pickup_at"])
    ret = db.parse(booking["expected_return_at"])

    if vid == booking["vehicle_id"]:
        hard.append("this is the vehicle that is being replaced")
    hard += fleet_monitor.hard_issues(vehicle, now)
    min_level = fleet_monitor.min_level_for(vehicle)
    if vehicle["level_pct"] < min_level:
        hard.append(f"{fleet_monitor.level_word(vehicle)} {vehicle['level_pct']:.0f}% is below the {min_level}% minimum")
    clashes = booking_engine.find_conflicts(conn, vid, pickup, ret, exclude_booking_id=booking["booking_id"], now=now)
    if clashes:
        hard.append("not free for the whole period (overlaps " + ", ".join(c["booking_id"] for c in clashes) + ")")

    km = branch_distance_km(booking["pickup_branch"], vehicle["branch"])
    if vehicle["category"] != booking["category"]:
        approval.append(f"category change {booking['category']} -> {vehicle['category']} (price/agreement differs)")
    if km > config.CFG["max_auto_pickup_shift_km"]:
        approval.append(f"pickup would shift {km:.1f} km (policy limit {config.CFG['max_auto_pickup_shift_km']:.0f} km)")

    # slack = free time before pickup (latest end of any earlier booking on this vehicle)
    latest_end = None
    for b in db.q(conn, "SELECT * FROM bookings WHERE vehicle_id=? AND status IN ('Confirmed','Active')", (vid,)):
        e = booking_engine.effective_end(b, now)
        if e <= pickup and (latest_end is None or e > latest_end):
            latest_end = e
    slack_h = 24.0 if latest_end is None else min(24.0, (pickup - latest_end).total_seconds() / 3600)
    score = (50 if vehicle["category"] == booking["category"] else 20)
    score += max(0.0, 30 - 1.5 * km)
    score += min(10.0, max(0.0, slack_h) / 2.4)
    score += min(10.0, max(0.0, vehicle["level_pct"] - min_level) / 6)
    info = Candidate(vid, vehicle["model"], vehicle["category"], vehicle["branch"],
                     vehicle["level_pct"], round(km, 1), round(score, 1), approval)
    return hard, approval, info


# --------------------------------------------------------------------------
# Planning (read-only)
# --------------------------------------------------------------------------
def plan_reassignment(conn, booking_id, now=None):
    now = now or db.get_now(conn)
    booking = booking_engine.get_booking(conn, booking_id)
    if booking is None:
        return ReassignmentPlan(booking_id, "", "none", reason=f"Booking {booking_id} not found.")
    plan = ReassignmentPlan(booking_id, booking["vehicle_id"], "none")
    if booking["status"] != "Confirmed":
        plan.reason = f"Booking is {booking['status']}; only Confirmed bookings can be reassigned."
        return plan

    eligible = []
    for v in fleet_monitor.list_vehicles(conn):
        hard, _approval, info = evaluate_vehicle(conn, v, booking, now)
        if hard:
            plan.rejected.append((v["vehicle_id"], hard))
        else:
            eligible.append(info)
    # Same-category, policy-clean candidates first; best score first inside each group.
    eligible.sort(key=lambda c: (not c.auto_ok, c.category != booking["category"], -c.score))
    plan.candidates = eligible
    if not eligible:
        plan.reason = "No vehicle passes all safety and availability checks for the whole booking period."
        return plan
    plan.best = eligible[0]
    if plan.best.auto_ok:
        plan.outcome = "auto"
        plan.reason = (f"{plan.best.vehicle_id} passes every check: same category, {plan.best.distance_km} km from the pickup "
                       f"branch, {plan.best.level_pct:.0f}% charge/fuel (rank score {plan.best.score}).")
    else:
        plan.outcome = "needs_approval"
        plan.reason = (f"Best safe option is {plan.best.vehicle_id} but it needs manager approval: "
                       + "; ".join(plan.best.approval_reasons) + ".")
    return plan


# --------------------------------------------------------------------------
# Execution (validates again, then writes)
# --------------------------------------------------------------------------
def apply_reassignment(conn, booking_id, new_vehicle_id, actor, reason, approved_by_manager=False, now=None):
    """
    Move a booking to another vehicle - but only after re-validating everything
    against the CURRENT database state. Records and notifications are written
    only if every hard check passes. Policy checks pass only with manager approval.
    """
    now = now or db.get_now(conn)
    booking = booking_engine.get_booking(conn, booking_id)
    vehicle = fleet_monitor.get_vehicle(conn, new_vehicle_id)
    if booking is None or vehicle is None:
        return {"ok": False, "message": "Blocked: booking or vehicle not found."}
    if booking["status"] != "Confirmed":
        return {"ok": False, "message": f"Blocked: booking {booking_id} is {booking['status']}, not Confirmed."}

    hard, approval, _info = evaluate_vehicle(conn, vehicle, booking, now)
    if hard:
        return {"ok": False, "message": f"Blocked: {new_vehicle_id} failed safety/availability checks - " + "; ".join(hard) + "."}
    if approval and not approved_by_manager:
        return {"ok": False, "message": f"Blocked: {new_vehicle_id} needs manager approval - " + "; ".join(approval) + "."}

    old_vid = booking["vehicle_id"]
    old_vehicle = fleet_monitor.get_vehicle(conn, old_vid)
    old_branch = booking["pickup_branch"]
    try:
        original = booking["original_vehicle_id"] or old_vid
        conn.execute(
            "UPDATE bookings SET vehicle_id=?, original_vehicle_id=?, pickup_branch=?, reassignment_reason=? WHERE booking_id=?",
            (new_vehicle_id, original, vehicle["branch"], reason, booking_id),
        )
        db.audit(conn, actor, "BOOKING_REASSIGNED", "booking", booking_id,
                 f"{old_vid} -> {new_vehicle_id}. {reason}" + (" (manager approved)" if approved_by_manager else ""))
        extra = {"reason": reason, "old_model": old_vehicle["model"], "old_reg": old_vehicle["registration"],
                 "old_branch": old_branch}
        notification_service.create_notification(
            conn, booking_id, "Booking Reassignment", reason, f"REASSIGN:{booking_id}:{old_vid}:{new_vehicle_id}", extra)
        notification_service.create_notification(
            conn, booking_id, "Replacement Confirmation", "Replacement vehicle confirmed",
            f"CONFIRM:{booking_id}:{new_vehicle_id}", extra)
        pickup_changed = vehicle["branch"] != old_branch
        if pickup_changed:
            notification_service.create_notification(
                conn, booking_id, "Pickup Change", f"Replacement vehicle is at {vehicle['branch']}",
                f"PICKUP:{booking_id}:{new_vehicle_id}", extra)
        fleet_monitor.sync_statuses(conn, now)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        return {"ok": False, "message": f"Blocked: unexpected error, nothing was changed ({exc})."}
    return {"ok": True, "message": f"Booking {booking_id} moved from {old_vid} to {new_vehicle_id}.",
            "old_vehicle": old_vid, "new_vehicle": new_vehicle_id, "pickup_changed": pickup_changed}


def plan_reasoning(plan):
    """Human-readable explanation of why a replacement was (or was not) chosen."""
    lines = [f"Booking {plan.booking_id}: replacing {plan.original_vehicle_id}. {plan.reason}"]
    if plan.candidates:
        lines.append("Eligible ranked: " + ", ".join(
            f"{c.vehicle_id} (score {c.score}, {c.distance_km} km{'' if c.auto_ok else ', needs approval'})"
            for c in plan.candidates[:4]))
    if plan.rejected:
        lines.append("Rejected: " + "; ".join(f"{v}: {r[0]}" for v, r in plan.rejected[:6])
                     + (" ..." if len(plan.rejected) > 6 else ""))
    return "\n".join(lines)
