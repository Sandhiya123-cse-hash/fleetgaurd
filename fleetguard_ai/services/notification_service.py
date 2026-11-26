"""
Customer notification SIMULATOR.

Messages are written to the `notifications` table and shown in the app.
Nothing is sent anywhere unless real delivery is explicitly enabled through
environment variables (FLEETGUARD_REAL_DELIVERY=1 + SMTP settings). Even then a
notification is marked "Sent" ONLY if the SMTP call actually succeeded.
Sample customers use example.com addresses, so real delivery would not reach anyone.
"""
import smtplib
from email.message import EmailMessage

import config
from database import db

TYPES = [
    "Booking Reassignment",
    "Replacement Confirmation",
    "Pickup Change",
    "Delayed Return",
    "Booking Cancellation",
]

SIMULATED_STATUS = "Logged in-app (simulated - not sent)"


def _context(conn, booking_id):
    b = db.q1(
        conn,
        """SELECT b.*, c.name AS customer_name, c.email, c.phone,
                  v.model AS vehicle_model, v.registration AS vehicle_reg, v.level_pct, v.fuel_type,
                  v.branch AS vehicle_branch,
                  ov.model AS orig_model, ov.registration AS orig_reg
           FROM bookings b
           JOIN customers c ON c.customer_id = b.customer_id
           JOIN vehicles v ON v.vehicle_id = b.vehicle_id
           LEFT JOIN vehicles ov ON ov.vehicle_id = b.original_vehicle_id
           WHERE b.booking_id=?""",
        (booking_id,),
    )
    return b


def build_message(ntype, ctx, extra):
    name = ctx["customer_name"]
    bid = ctx["booking_id"]
    pickup = ctx["pickup_at"][:16]
    if ntype == "Booking Reassignment":
        return (f"Hello {name}, your booking {bid} has been moved from {extra.get('old_model', ctx['orig_model'])} "
                f"({extra.get('old_reg', ctx['orig_reg'])}) to {ctx['vehicle_model']} ({ctx['vehicle_reg']}). "
                f"Reason: {extra.get('reason', 'vehicle unavailable')}. Pickup: {pickup} at {ctx['pickup_branch']}. "
                f"Your agreed category and rate are unchanged.")
    if ntype == "Replacement Confirmation":
        word = "battery" if ctx["fuel_type"] == "Electric" else "fuel"
        return (f"Hello {name}, this confirms your replacement vehicle for booking {bid}: "
                f"{ctx['vehicle_model']} ({ctx['vehicle_reg']}), {ctx['category']} category, "
                f"{ctx['level_pct']:.0f}% {word}. Pickup {pickup} at {ctx['pickup_branch']}.")
    if ntype == "Pickup Change":
        return (f"Hello {name}, the pickup point for booking {bid} has changed from "
                f"{extra.get('old_branch', '-')} to {ctx['pickup_branch']}. "
                f"Pickup time is {pickup}. We apologise for the inconvenience.")
    if ntype == "Delayed Return":
        return (f"Hello {name}, the vehicle for booking {bid} may be delayed because the previous rental has not "
                f"been returned yet. We are arranging an alternative and will confirm shortly. "
                f"Scheduled pickup: {pickup} at {ctx['pickup_branch']}.")
    if ntype == "Booking Cancellation":
        return (f"Hello {name}, booking {bid} (pickup {pickup}) has been cancelled. "
                f"Reason: {extra.get('reason', 'cancelled')}. Any applicable refund will be handled by the branch team.")
    raise ValueError(f"Unknown notification type {ntype}")


def _try_real_delivery(ctx, message):
    """Optional SMTP delivery. Returns the honest delivery status string."""
    if not (config.REAL_DELIVERY and config.SMTP_HOST and config.SMTP_FROM):
        return SIMULATED_STATUS
    try:
        msg = EmailMessage()
        msg["Subject"] = f"FleetGuard update for booking {ctx['booking_id']}"
        msg["From"] = config.SMTP_FROM
        msg["To"] = ctx["email"]
        msg.set_content(message)
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=10) as s:
            s.starttls()
            if config.SMTP_USER:
                s.login(config.SMTP_USER, config.SMTP_PASSWORD)
            s.send_message(msg)
        return "Sent via SMTP"
    except Exception as exc:  # never pretend it worked
        return f"Delivery failed: {type(exc).__name__}"


def create_notification(conn, booking_id, ntype, reason, dedupe_key, extra=None):
    """
    Create one notification. Returns the new notification id, or None if a
    notification with the same dedupe_key already exists (prevents spam on repeated runs).
    The caller is responsible for committing.
    """
    extra = extra or {}
    if conn.execute("SELECT 1 FROM notifications WHERE dedupe_key=?", (dedupe_key,)).fetchone():
        return None
    ctx = _context(conn, booking_id)
    if ctx is None:
        raise ValueError(f"Unknown booking {booking_id}")
    message = build_message(ntype, ctx, extra)
    status = _try_real_delivery(ctx, message)
    cur = conn.execute(
        """INSERT INTO notifications(booking_id, customer_id, customer_name, type, message, reason,
               created_at, delivery_status, dedupe_key) VALUES (?,?,?,?,?,?,?,?,?)""",
        (booking_id, ctx["customer_id"], ctx["customer_name"], ntype, message, reason,
         db.fmt(db.get_now(conn)), status, dedupe_key),
    )
    conn.execute("UPDATE bookings SET notification_status=? WHERE booking_id=?",
                 (f"{ntype} - {'sent' if status == 'Sent via SMTP' else 'logged (simulated)'}", booking_id))
    db.audit(conn, "notification_service", "NOTIFICATION_CREATED", "booking", booking_id,
             f"{ntype}: {status}")
    return cur.lastrowid
