"""
Booking engine: create / edit / cancel bookings with strict validation.

The single source of truth for "is this vehicle free for this time window?" is
find_conflicts(). The reassignment engine and the dashboard both use it, so
double-booking is prevented in exactly one place.
"""
import math
import re
from datetime import datetime, timedelta

import config
from database import db
from services import fleet_monitor, notification_service

BLOCKING_STATUSES = ("Confirmed", "Active")


# --------------------------------------------------------------------------
# Availability
# --------------------------------------------------------------------------
def effective_end(booking, now):
    """
    When is the vehicle really free again?
    A normal booking ends at its expected return. An ACTIVE booking that is already
    late is assumed to stay out for another `overdue_assumed_extension_h` hours
    (we do not know when the customer will return).
    """
    end = db.parse(booking["expected_return_at"])
    if booking["status"] == "Active" and booking.get("actual_return_at") in (None, "") and now > end:
        end = max(end, now + timedelta(hours=config.CFG["overdue_assumed_extension_h"]))
    return end


def find_conflicts(conn, vehicle_id, start, end, exclude_booking_id=None, now=None):
    """
    Bookings that clash with [start, end) on this vehicle, including the
    turnaround buffer (cleaning / check-in time) between two bookings.
    """
    now = now or db.get_now(conn)
    buf = timedelta(minutes=config.CFG["turnaround_buffer_min"])
    clashes = []
    rows = db.q(
        conn,
        "SELECT * FROM bookings WHERE vehicle_id=? AND status IN ('Confirmed','Active')",
        (vehicle_id,),
    )
    for b in rows:
        if exclude_booking_id and b["booking_id"] == exclude_booking_id:
            continue
        b_start = db.parse(b["pickup_at"])
        b_end = effective_end(b, now)
        if start < b_end + buf and b_start < end + buf:
            clashes.append(b)
    return clashes


def upcoming_bookings(conn, now=None, horizon_h=None):
    now = now or db.get_now(conn)
    rows = db.q(conn, "SELECT * FROM bookings WHERE status='Confirmed' ORDER BY pickup_at")
    if horizon_h is None:
        return [b for b in rows if db.parse(b["pickup_at"]) >= now]
    limit = now + timedelta(hours=horizon_h)
    return [b for b in rows if db.parse(b["pickup_at"]) <= limit]


def get_booking(conn, booking_id):
    return db.q1(
        conn,
        """SELECT b.*, c.name AS customer_name, c.email, c.phone
           FROM bookings b JOIN customers c ON c.customer_id=b.customer_id WHERE b.booking_id=?""",
        (booking_id,),
    )


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------
def validate_booking(conn, vehicle_id, pickup, ret, exclude_booking_id=None, now=None):
    """Return a list of human-readable problems (empty list = booking is valid)."""
    now = now or db.get_now(conn)
    errors = []
    if not isinstance(pickup, datetime) or not isinstance(ret, datetime):
        return ["Pickup and return must be valid date/times."]
    if ret <= pickup:
        errors.append("Return time must be after pickup time.")
        return errors
    hours = (ret - pickup).total_seconds() / 3600
    if hours < 1:
        errors.append("Minimum booking length is 1 hour.")
    if hours > config.CFG["max_booking_days"] * 24:
        errors.append(f"Maximum booking length is {config.CFG['max_booking_days']} days.")
    if exclude_booking_id is None and pickup < now - timedelta(minutes=5):
        errors.append("Pickup time is in the past.")

    v = fleet_monitor.get_vehicle(conn, vehicle_id) if vehicle_id else None
    if v is None:
        errors.append(f"Vehicle '{vehicle_id}' does not exist.")
        return errors
    issues = fleet_monitor.hard_issues(v, now)
    if issues:
        errors.append(f"{vehicle_id} cannot be booked: " + "; ".join(issues) + ".")
    horizon = now + timedelta(hours=config.CFG["upcoming_horizon_h"])
    min_level = fleet_monitor.min_level_for(v)
    if pickup <= horizon and v["level_pct"] < min_level:
        errors.append(
            f"{vehicle_id} has only {v['level_pct']:.0f}% {fleet_monitor.level_word(v)} "
            f"(minimum {min_level}% for a booking starting soon)."
        )
    for c in find_conflicts(conn, vehicle_id, pickup, ret, exclude_booking_id, now):
        errors.append(
            f"{vehicle_id} is not available: overlaps booking {c['booking_id']} "
            f"({c['pickup_at'][:16]} -> {c['expected_return_at'][:16]}, incl. "
            f"{config.CFG['turnaround_buffer_min']} min turnaround)."
        )
    return errors


def _validate_customer(name, email, phone):
    errors = []
    if not name or not name.strip():
        errors.append("Customer name is required.")
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", (email or "").strip()):
        errors.append("A valid e-mail address is required (use fictional sample data).")
    if len(re.sub(r"\D", "", phone or "")) < 8:
        errors.append("Phone number must contain at least 8 digits.")
    return errors


def _next_booking_id(conn):
    row = conn.execute("SELECT MAX(CAST(SUBSTR(booking_id, 4) AS INTEGER)) AS m FROM bookings").fetchone()
    return f"BK-{(row['m'] or 1000) + 1}"


# --------------------------------------------------------------------------
# Create / edit / cancel
# --------------------------------------------------------------------------
def create_booking(conn, name, email, phone, vehicle_id, pickup, ret, notes="", actor="dashboard", now=None):
    now = now or db.get_now(conn)
    errors = _validate_customer(name, email, phone) + validate_booking(conn, vehicle_id, pickup, ret, None, now)
    if errors:
        return {"ok": False, "message": " ".join(errors), "errors": errors}
    v = fleet_monitor.get_vehicle(conn, vehicle_id)
    try:
        row = conn.execute("SELECT customer_id FROM customers WHERE lower(email)=lower(?)", (email.strip(),)).fetchone()
        if row:
            cust_id = row["customer_id"]
        else:
            cust_id = conn.execute(
                "INSERT INTO customers(name, email, phone) VALUES (?,?,?)",
                (name.strip(), email.strip(), phone.strip()),
            ).lastrowid
        bid = _next_booking_id(conn)
        hours = (ret - pickup).total_seconds() / 3600
        conn.execute(
            """INSERT INTO bookings(booking_id, customer_id, vehicle_id, category, pickup_branch, pickup_at,
                   expected_return_at, return_status, duration_hours, status, price_per_day, notification_status,
                   notes, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (bid, cust_id, vehicle_id, v["category"], v["branch"], db.fmt(pickup), db.fmt(ret), "Not Returned",
             round(hours, 1), "Confirmed", config.CATEGORY_PRICE[v["category"]], "None", notes, db.fmt(now)),
        )
        db.audit(conn, actor, "BOOKING_CREATED", "booking", bid, f"{vehicle_id} {db.fmt(pickup)} -> {db.fmt(ret)}")
        fleet_monitor.sync_statuses(conn, now)
        conn.commit()
        return {"ok": True, "message": f"Booking {bid} confirmed on {vehicle_id}.", "booking_id": bid}
    except Exception as exc:
        conn.rollback()
        return {"ok": False, "message": f"Could not create booking: {exc}", "errors": [str(exc)]}


def edit_booking(conn, booking_id, pickup, ret, vehicle_id=None, notes=None, actor="dashboard", now=None):
    now = now or db.get_now(conn)
    b = get_booking(conn, booking_id)
    if b is None:
        return {"ok": False, "message": f"Booking {booking_id} not found."}
    if b["status"] != "Confirmed":
        return {"ok": False, "message": f"Only Confirmed bookings can be edited (this one is {b['status']})."}
    vehicle_id = vehicle_id or b["vehicle_id"]
    errors = validate_booking(conn, vehicle_id, pickup, ret, exclude_booking_id=booking_id, now=now)
    if errors:
        return {"ok": False, "message": " ".join(errors), "errors": errors}
    v = fleet_monitor.get_vehicle(conn, vehicle_id)
    if v["category"] != b["category"]:
        return {"ok": False, "message": f"{vehicle_id} is {v['category']}; this booking is {b['category']}. "
                                        f"Category changes need a manager (use reassignment)."}
    try:
        pickup_changed = db.fmt(pickup) != b["pickup_at"]
        old_branch = b["pickup_branch"]
        conn.execute(
            """UPDATE bookings SET vehicle_id=?, pickup_at=?, expected_return_at=?, duration_hours=?,
                   pickup_branch=?, notes=COALESCE(?, notes) WHERE booking_id=?""",
            (vehicle_id, db.fmt(pickup), db.fmt(ret), round((ret - pickup).total_seconds() / 3600, 1),
             v["branch"], notes, booking_id),
        )
        db.audit(conn, actor, "BOOKING_EDITED", "booking", booking_id,
                 f"{vehicle_id} {db.fmt(pickup)} -> {db.fmt(ret)}")
        if pickup_changed or v["branch"] != old_branch:
            notification_service.create_notification(
                conn, booking_id, "Pickup Change", "Booking edited: pickup details changed",
                f"EDIT:{booking_id}:{db.fmt(pickup)}:{v['branch']}", {"old_branch": old_branch})
        fleet_monitor.sync_statuses(conn, now)
        conn.commit()
        return {"ok": True, "message": f"Booking {booking_id} updated."}
    except Exception as exc:
        conn.rollback()
        return {"ok": False, "message": f"Could not edit booking: {exc}"}


def cancel_booking(conn, booking_id, reason="Cancelled by operator", actor="dashboard", notify=True, now=None):
    now = now or db.get_now(conn)
    b = get_booking(conn, booking_id)
    if b is None:
        return {"ok": False, "message": f"Booking {booking_id} not found."}
    if b["status"] != "Confirmed":
        return {"ok": False, "message": f"Only Confirmed bookings can be cancelled (this one is {b['status']})."}
    try:
        conn.execute("UPDATE bookings SET status='Cancelled', return_status='Cancelled' WHERE booking_id=?", (booking_id,))
        db.audit(conn, actor, "BOOKING_CANCELLED", "booking", booking_id, reason)
        if notify:
            notification_service.create_notification(
                conn, booking_id, "Booking Cancellation", reason, f"CANCEL:{booking_id}", {"reason": reason})
        fleet_monitor.sync_statuses(conn, now)
        conn.commit()
        return {"ok": True, "message": f"Booking {booking_id} cancelled."}
    except Exception as exc:
        conn.rollback()
        return {"ok": False, "message": f"Could not cancel booking: {exc}"}
