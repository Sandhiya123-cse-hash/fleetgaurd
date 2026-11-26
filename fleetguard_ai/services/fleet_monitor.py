"""
Fleet monitor: reading vehicle state and keeping vehicle status consistent.

KEY SAFETY RULE (enforced in set_vehicle_status):
    The agent may *restrict* a vehicle (Under Maintenance / Unsafe / Immobilised)
    but may NEVER release a restricted vehicle. Only a human manager can lift
    an Unsafe/Immobilised lock or return a blocked vehicle to service.
"""
from datetime import datetime, timedelta

import config
from database import db

BLOCKED = config.BLOCKED_STATUSES
LOCKED = config.LOCKED_STATUSES


class SafetyBlocked(Exception):
    """Raised when something tries to bypass a safety restriction without human authorisation."""


# --------------------------------------------------------------------------
# Pure helpers
# --------------------------------------------------------------------------
def service_status_for(due_date_str, now):
    """OK / Due Soon / Overdue from the service due date (date comparison, not string)."""
    due = datetime.strptime(due_date_str, config.DATE_FMT).date()
    today = now.date()
    if due < today:
        return "Overdue"
    if (due - today).days <= config.CFG["service_due_soon_days"]:
        return "Due Soon"
    return "OK"


def min_level_for(vehicle):
    """Minimum fuel/battery % a vehicle needs before it can be given to a customer."""
    return config.CFG["min_assign_level_pct"].get(vehicle["fuel_type"], 30)


def level_word(vehicle):
    return "battery" if vehicle["fuel_type"] == "Electric" else "fuel"


def hard_issues(vehicle, now):
    """
    Reasons this vehicle can NEVER be rented or used as a replacement right now.
    These are deterministic safety rules - no LLM or user setting can override them.
    """
    issues = []
    if vehicle["status"] in BLOCKED:
        issues.append(f"vehicle status is {vehicle['status']}")
    if vehicle["safety_inspection_status"] == "Failed":
        issues.append("safety inspection failed")
    if vehicle["damage_status"] in ("Major", "Disputed"):
        issues.append(f"unresolved {vehicle['damage_status'].lower()} damage")
    if service_status_for(vehicle["service_due_date"], now) == "Overdue":
        issues.append("service is overdue")
    return issues


# --------------------------------------------------------------------------
# Reads
# --------------------------------------------------------------------------
def get_vehicle(conn, vehicle_id):
    return db.q1(conn, "SELECT * FROM vehicles WHERE vehicle_id=?", (vehicle_id,))


def list_vehicles(conn):
    return db.q(conn, "SELECT * FROM vehicles ORDER BY vehicle_id")


# --------------------------------------------------------------------------
# Writes
# --------------------------------------------------------------------------
def set_vehicle_status(conn, vehicle_id, new_status, actor, reason, human=False):
    """
    Change a vehicle's status with the safety guard applied.
    `human=True` must only be passed by manager-authorised workflows.
    """
    v = get_vehicle(conn, vehicle_id)
    if v is None:
        raise ValueError(f"Unknown vehicle {vehicle_id}")
    old = v["status"]
    if new_status not in config.VEHICLE_STATUSES:
        raise ValueError(f"Invalid status {new_status}")
    # Guard 1: an Unsafe / Immobilised vehicle cannot change status without a human.
    if old in LOCKED and new_status != old and not human:
        raise SafetyBlocked(
            f"{vehicle_id} is {old}. Only a manager can change this; automated change to "
            f"'{new_status}' blocked."
        )
    # Guard 2: a vehicle that is blocked cannot go back into service without a human.
    if old in BLOCKED and new_status not in BLOCKED and not human:
        raise SafetyBlocked(
            f"{vehicle_id} is {old}. Returning it to service needs manager authorisation."
        )
    if old == new_status:
        return False
    conn.execute(
        "UPDATE vehicles SET status=?, status_reason=? WHERE vehicle_id=?",
        (new_status, reason, vehicle_id),
    )
    db.audit(conn, actor, "VEHICLE_STATUS_CHANGED", "vehicle", vehicle_id,
             f"{old} -> {new_status}. {reason}")
    return True


def sync_statuses(conn, now=None):
    """
    Derive each vehicle's status from the bookings (Observe step):
        blocked vehicles keep their status (only humans release them),
        active booking  -> On Rental / Overdue,
        pickup soon     -> Booked,
        otherwise       -> Available.
    Also refreshes service_status and current_booking_id.
    """
    now = now or db.get_now(conn)
    grace = timedelta(minutes=config.CFG["overdue_grace_min"])
    window = timedelta(hours=config.CFG["booked_status_window_h"])

    active = {}
    for b in db.q(conn, "SELECT * FROM bookings WHERE status='Active' ORDER BY pickup_at"):
        active.setdefault(b["vehicle_id"], b)
    booked_soon = set()
    for b in db.q(conn, "SELECT vehicle_id, pickup_at FROM bookings WHERE status='Confirmed'"):
        if db.parse(b["pickup_at"]) <= now + window:
            booked_soon.add(b["vehicle_id"])

    for v in list_vehicles(conn):
        cur = active.get(v["vehicle_id"])
        cur_id = cur["booking_id"] if cur else None
        if v["status"] in BLOCKED:
            new_status = v["status"]
        elif cur:
            overdue = now > db.parse(cur["expected_return_at"]) + grace
            new_status = "Overdue" if overdue else "On Rental"
        elif v["vehicle_id"] in booked_soon:
            new_status = "Booked"
        else:
            new_status = "Available"
        svc = service_status_for(v["service_due_date"], now)
        if (new_status, cur_id, svc) != (v["status"], v["current_booking_id"], v["service_status"]):
            conn.execute(
                "UPDATE vehicles SET status=?, current_booking_id=?, service_status=? WHERE vehicle_id=?",
                (new_status, cur_id, svc, v["vehicle_id"]),
            )
