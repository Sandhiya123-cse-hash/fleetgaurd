"""Booking validation: overlap prevention, availability, bad inputs, edit/cancel."""
from datetime import timedelta

from database import db
from services import booking_engine as be


def _create(conn, vehicle, start_h, end_h, email="t.user@example.com"):
    now = db.get_now(conn)
    return be.create_booking(conn, "Test User", email, "+91 90000 99999", vehicle,
                             now + timedelta(hours=start_h), now + timedelta(hours=end_h))


def test_free_vehicle_can_be_booked(conn):
    r = _create(conn, "V-006", 60, 80)
    assert r["ok"], r["message"]
    assert db.q1(conn, "SELECT status FROM bookings WHERE booking_id=?", (r["booking_id"],))["status"] == "Confirmed"


def test_overlapping_booking_is_rejected(conn):
    # V-001 already has a confirmed booking +5h -> +29h
    r = _create(conn, "V-001", 10, 20)
    assert not r["ok"] and "overlaps" in r["message"]


def test_turnaround_buffer_enforced(conn):
    # existing booking on V-001 ends at +29h; starting 10 min later violates the 30 min buffer
    r = _create(conn, "V-001", 29 + 10 / 60, 40)
    assert not r["ok"]
    ok = _create(conn, "V-001", 29 + 45 / 60, 40)
    assert ok["ok"], ok["message"]


def test_overlap_with_active_rental_rejected(conn):
    r = _create(conn, "V-003", 1, 5)          # V-003 is on rental until +14h
    assert not r["ok"]


def test_unsafe_immobilised_and_maintenance_vehicles_cannot_be_booked(conn):
    for vid in ("V-012", "V-008"):
        assert not _create(conn, vid, 100, 110)["ok"]
    conn.execute("UPDATE vehicles SET status='Immobilised' WHERE vehicle_id='V-006'")
    conn.commit()
    assert not _create(conn, "V-006", 100, 110)["ok"]


def test_overdue_service_vehicle_cannot_be_booked(conn):
    assert not _create(conn, "V-014", 100, 110)["ok"]


def test_low_fuel_vehicle_cannot_be_booked_for_soon(conn):
    r = _create(conn, "V-004", 3, 6)           # 7% fuel, pickup inside the horizon
    assert not r["ok"] and "fuel" in r["message"]


def test_invalid_inputs_rejected(conn):
    now = db.get_now(conn)
    assert not be.create_booking(conn, "", "bad-email", "12", "V-006", now + timedelta(hours=60), now + timedelta(hours=70))["ok"]
    assert not _create(conn, "V-006", 70, 60)["ok"]                      # return before pickup
    assert not _create(conn, "V-006", -48, -40)["ok"]                    # in the past
    assert not _create(conn, "V-999", 60, 70)["ok"]                      # unknown vehicle
    assert not _create(conn, "V-006", 60, 60 + 24 * 40)["ok"]            # longer than max days


def test_edit_cannot_create_conflict_but_may_keep_own_slot(conn):
    r = _create(conn, "V-006", 60, 80)
    bid = r["booking_id"]
    now = db.get_now(conn)
    assert be.edit_booking(conn, bid, now + timedelta(hours=61), now + timedelta(hours=81))["ok"]
    bad = be.edit_booking(conn, bid, now + timedelta(hours=30), now + timedelta(hours=50))   # clashes with BK on V-006 (+22..+46)
    assert not bad["ok"]


def test_cancel_creates_notification_and_frees_vehicle(conn):
    r = _create(conn, "V-006", 60, 80)
    c = be.cancel_booking(conn, r["booking_id"], "Customer request")
    assert c["ok"]
    assert db.q1(conn, "SELECT type FROM notifications WHERE booking_id=?", (r["booking_id"],))["type"] == "Booking Cancellation"
    assert _create(conn, "V-006", 60, 80, email="other@example.com")["ok"]
    assert not be.cancel_booking(conn, r["booking_id"])["ok"]            # cannot cancel twice
