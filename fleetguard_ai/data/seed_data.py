"""
Demo data for FleetGuard AI.

EVERYTHING here is SIMULATED / FICTIONAL: vehicles, customers (names, e-mails on
example.com, phone numbers), locations and history. Nothing is tracked in real life.

All times are offsets (in hours) from the demo "now" so the scenario always works,
whenever the app is first launched. The data is deliberately shaped so that the very first agent run has interesting work to do:

  * V-005 is overdue and its next booking (BK-1027) is at risk   -> automatic reassignment
  * V-012 is Unsafe and has a booking in 20h                     -> automatic reassignment + safety escalation
  * V-004 (7% fuel), V-020 (12% battery), V-016 (14% fuel)       -> bookings protected, refuel recommended
  * V-014 service is overdue, booking in 30h                     -> vehicle withheld; the only SUV replacement is
                                                                    20 km away, so a manager must approve
  * V-008 is under maintenance (agent can never release it)
"""
import random
from datetime import datetime, timedelta

import config
from database import db

# ---------------------------------------------------------------------------
# Fictional fleet: (id, registration, category, model, fuel_type, branch, level, status, due_in_days)
# status is only a *seed hint* for blocked vehicles; others are derived from bookings.
# ---------------------------------------------------------------------------
VEHICLES = [
    ("V-001", "TN 09 FG 1001", "Economy", "Maruti Swift", "Petrol", "Guindy Hub", 62, None, 55),
    ("V-002", "TN 09 FG 1002", "Economy", "Hyundai i20", "Petrol", "Guindy Hub", 78, None, 90),
    ("V-003", "TN 09 FG 1003", "Economy", "Tata Tiago", "Petrol", "Anna Nagar", 55, None, 120),
    ("V-004", "TN 09 FG 1004", "Economy", "Maruti Baleno", "Petrol", "OMR Tech Park", 7, None, 75),
    ("V-005", "TN 09 FG 1005", "Economy", "Maruti Swift", "Petrol", "Airport Terminal", 41, None, 66),
    ("V-006", "TN 09 FG 1006", "Economy", "Hyundai i20", "Petrol", "OMR Tech Park", 66, None, 140),
    ("V-007", "TN 09 FG 1007", "Sedan", "Honda City", "Petrol", "Guindy Hub", 70, None, 95),
    ("V-008", "TN 09 FG 1008", "Sedan", "Hyundai Verna", "Petrol", "Anna Nagar", 80, "Under Maintenance", 20),
    ("V-009", "TN 09 FG 1009", "Sedan", "Skoda Slavia", "Petrol", "Airport Terminal", 58, None, 105),
    ("V-010", "TN 09 FG 1010", "Sedan", "Maruti Ciaz", "Diesel", "OMR Tech Park", 64, None, 9),
    ("V-011", "TN 09 FG 1011", "Sedan", "Honda City", "Petrol", "Guindy Hub", 49, None, 150),
    ("V-012", "TN 09 FG 1012", "Sedan", "VW Virtus", "Petrol", "Airport Terminal", 72, "Unsafe", 80),
    ("V-013", "TN 09 FG 1013", "SUV", "Hyundai Creta", "Diesel", "Guindy Hub", 24, None, 70),
    ("V-014", "TN 09 FG 1014", "SUV", "Mahindra XUV700", "Diesel", "OMR Tech Park", 68, None, -4),
    ("V-015", "TN 09 FG 1015", "SUV", "Tata Nexon", "Petrol", "Anna Nagar", 52, None, 110),
    ("V-016", "TN 09 FG 1016", "SUV", "Kia Seltos", "Petrol", "Airport Terminal", 14, None, 85),
    ("V-017", "TN 09 FG 1017", "SUV", "Mahindra Scorpio-N", "Diesel", "Guindy Hub", 75, None, 130),
    ("V-018", "TN 09 FG 1018", "SUV", "Tata Harrier", "Diesel", "Anna Nagar", 83, None, 160),
    ("V-019", "TN 09 FG 1019", "Electric", "Tata Nexon EV", "Electric", "Guindy Hub", 47, None, 100),
    ("V-020", "TN 09 FG 1020", "Electric", "Tata Tigor EV", "Electric", "OMR Tech Park", 12, None, 92),
    ("V-021", "TN 09 FG 1021", "Electric", "MG ZS EV", "Electric", "Airport Terminal", 55, None, 118),
    ("V-022", "TN 09 FG 1022", "Electric", "Mahindra XUV400", "Electric", "Anna Nagar", 85, None, 135),
    ("V-023", "TN 09 FG 1023", "Electric", "Tata Tiago EV", "Electric", "Guindy Hub", 92, None, 145),
    ("V-024", "TN 09 FG 1024", "Electric", "Tata Punch EV", "Electric", "OMR Tech Park", 90, None, 125),
]

CUSTOMER_NAMES = [
    "Aarav Menon", "Diya Krishnan", "Vihaan Reddy", "Ananya Iyer", "Rohan Nair",
    "Meera Subramanian", "Karthik Rajan", "Priya Venkatesh", "Arjun Pillai", "Sneha Balaji",
    "Nikhil Sharma", "Kavya Narayanan", "Rahul Deshmukh", "Ishita Banerjee", "Siddharth Rao",
    "Pooja Chandran", "Aditya Kulkarni", "Lakshmi Gopal", "Varun Mehta", "Divya Ramesh",
    "Harish Kumar", "Nandini Srinivasan", "Manoj Pandian", "Swathi Mohan", "Gokul Anand",
    "Tanvi Joshi", "Yash Patel", "Revathi Murugan", "Imran Sheikh", "Fatima Noor",
]

# (vehicle, pickup_h, return_h, status, sim_delay_min)
# --- completed history (older than "now") ---
HISTORY = [
    ("V-001", -100, -50, "Completed", 0), ("V-002", -120, -96, "Completed", 90),
    ("V-003", -90, -40, "Completed", 0), ("V-004", -100, -70, "Completed", 0),
    ("V-006", -90, -60, "Completed", 0), ("V-007", -60, -20, "Completed", 120),
    ("V-010", -140, -110, "Completed", 0), ("V-014", -80, -50, "Completed", 0),
    ("V-016", -110, -84, "Completed", 45), ("V-017", -70, -40, "Completed", 0),
    ("V-018", -60, -30, "Completed", 0), ("V-020", -130, -100, "Completed", 0),
    ("V-022", -50, -26, "Completed", 0), ("V-023", -95, -70, "Completed", 0),
    ("V-024", -40, -12, "Completed", 0),
]
# --- rentals in progress ---
ACTIVE = [
    ("V-001", -30, 2, "Active", 0),     # BK next: returns soon, has a follow-up booking (overdue scenario target)
    ("V-003", -20, 14, "Active", 0),
    ("V-007", -10, 20, "Active", 0),
    ("V-009", -50, 3, "Active", 0),
    ("V-013", -26, 26, "Active", 0),
    ("V-015", -8, 40, "Active", 0),
    ("V-019", -5, 7, "Active", 0),
    ("V-021", -75, 1, "Active", 0),
    ("V-005", -52, -4, "Active", 720),  # ALREADY OVERDUE at seed time (renter will be 12h late)
    ("V-011", -3, 45, "Active", 0),
]
# --- upcoming confirmed bookings ---
UPCOMING = [
    ("V-001", 5, 29, "Confirmed", 0),
    ("V-005", 6, 30, "Confirmed", 0),    # hit by the overdue V-005
    ("V-012", 20, 44, "Confirmed", 0),   # on an Unsafe vehicle
    ("V-014", 30, 54, "Confirmed", 0),   # service overdue vehicle
    ("V-016", 4, 28, "Confirmed", 0),    # low fuel (14%) - recommendation only
    ("V-004", 10, 34, "Confirmed", 0),   # 7% fuel: unfit
    ("V-020", 12, 36, "Confirmed", 0),   # 12% battery: low, not critical
    ("V-022", 2, 10, "Confirmed", 0),
    ("V-023", 15, 63, "Confirmed", 0),
    ("V-018", 8, 20, "Confirmed", 0),
    ("V-002", 50, 74, "Confirmed", 0),
    ("V-010", 60, 84, "Confirmed", 0),
    ("V-024", 3, 9, "Confirmed", 0),
    ("V-006", 22, 46, "Confirmed", 0),
    ("V-017", 28, 52, "Confirmed", 0),
]
CANCELLED = [("V-002", 100, 120, "Cancelled", 0), ("V-012", 90, 110, "Cancelled", 0)]

# Past (already resolved) incidents so charts have a 7-day history.
# (days_ago, hours_to_resolve, type, severity, vehicle, risk, description)
HISTORIC_INCIDENTS = [
    (6, 3.0, "Overdue Return", "Medium", "V-007", 41, "Return was 2h late (simulated history)."),
    (6, 6.0, "Low Battery/Fuel", "Medium", "V-016", 35, "Fuel dropped to 18% (simulated history)."),
    (5, 1.5, "Overdue Return", "Low", "V-002", 22, "Return was 1h late (simulated history)."),
    (4, 9.0, "Service Overdue", "Medium", "V-010", 38, "Service 2 days overdue (simulated history)."),
    (3, 2.5, "Overdue Return", "High", "V-016", 58, "Return was 4h late (simulated history)."),
    (3, 4.0, "Booking At Risk", "Medium", "V-014", 44, "Pickup threatened by late return (simulated history)."),
    (2, 12.0, "Damage Reported", "Medium", "V-018", 40, "Minor scratch on return (simulated history)."),
    (2, 1.0, "Low Battery/Fuel", "High", "V-004", 52, "Fuel dropped to 8% (simulated history)."),
    (1, 2.0, "Overdue Return", "Medium", "V-003", 37, "Return was 2h late (simulated history)."),
    (1, 5.0, "Booking At Risk", "High", "V-011", 55, "Vehicle failed inspection before pickup (simulated history)."),
]


def _round_now():
    return datetime.now().replace(second=0, microsecond=0)


def _slug(name):
    return name.lower().replace(" ", ".")


def seed_database(conn, base_now=None):
    """Fill an empty database with fictional demo data."""
    base_now = base_now or _round_now()
    rng = random.Random(config.CFG["sim_seed"])
    db.set_now(conn, base_now)
    ts = db.fmt

    # ---- vehicles ---------------------------------------------------------
    for (vid, reg, cat, model, fuel, branch, level, status, due_days) in VEHICLES:
        blat, blon = config.BRANCHES[branch]
        lat = blat + rng.uniform(-0.004, 0.004)
        lon = blon + rng.uniform(-0.004, 0.004)
        due = (base_now + timedelta(days=due_days)).strftime(config.DATE_FMT)
        service_status = "Overdue" if due_days < 0 else ("Due Soon" if due_days <= config.CFG["service_due_soon_days"] else "OK")
        inspection, notes, reason = "Passed", "Routine inspection passed (simulated).", None
        if vid == "V-012":
            inspection = "Failed"
            notes = "Simulated inspection: front brake pad wear below legal limit. Do not rent."
            reason = "Failed safety inspection (simulated)."
        if vid == "V-008":
            inspection = "Pending"
            notes = "Planned preventive maintenance in workshop (simulated)."
            reason = "Planned preventive maintenance (simulated)."
        conn.execute(
            """INSERT INTO vehicles(vehicle_id, registration, category, model, fuel_type, branch,
                   location_name, latitude, longitude, level_pct, status, status_reason,
                   service_due_date, service_status, damage_status, safety_inspection_status,
                   inspection_notes, last_telemetry_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (vid, reg, cat, model, fuel, branch, f"{branch} (parked)", lat, lon, float(level),
             status or "Available", reason, due, service_status, "None", inspection, notes, ts(base_now)),
        )

    # ---- customers + bookings -------------------------------------------------
    customers = {}
    for i, name in enumerate(CUSTOMER_NAMES):
        cur = conn.execute(
            "INSERT INTO customers(name, email, phone) VALUES (?,?,?)",
            (name, f"{_slug(name)}@example.com", f"+91 90000 {10001 + i}"),
        )
        customers[i] = cur.lastrowid

    vehicle_info = {v[0]: v for v in VEHICLES}
    n = 0
    for group in (HISTORY, ACTIVE, UPCOMING, CANCELLED):
        for (vid, p_h, r_h, status, delay) in group:
            n += 1
            bid = f"BK-{1000 + n}"
            v = vehicle_info[vid]
            pickup = base_now + timedelta(hours=p_h)
            ret = base_now + timedelta(hours=r_h)
            actual, ret_status = None, "Not Returned"
            if status == "Completed":
                actual = ret + timedelta(minutes=delay)
                ret_status = "Returned Late" if delay > config.CFG["overdue_grace_min"] else "Returned On Time"
            if status == "Cancelled":
                ret_status = "Cancelled"
            duration = (ret - pickup).total_seconds() / 3600
            created = min(pickup - timedelta(hours=36), base_now - timedelta(hours=1))
            conn.execute(
                """INSERT INTO bookings(booking_id, customer_id, vehicle_id, category, pickup_branch,
                       pickup_at, expected_return_at, actual_return_at, return_status, duration_hours,
                       status, price_per_day, notification_status, sim_delay_min, notes, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (bid, customers[(n - 1) % len(customers)], vid, v[2], v[5], ts(pickup), ts(ret),
                 ts(actual) if actual else None, ret_status, round(duration, 1), status,
                 config.CATEGORY_PRICE[v[2]], "None", delay, "Sample booking (simulated).", ts(created)),
            )

    # ---- historic resolved incidents + agent actions (for analytics) ----------
    for i, (days_ago, hrs, itype, sev, vid, risk, desc) in enumerate(HISTORIC_INCIDENTS):
        created = base_now - timedelta(days=days_ago, hours=2)
        resolved = created + timedelta(hours=hrs)
        conn.execute(
            """INSERT INTO incidents(type, severity, risk_score, vehicle_id, booking_id, description, summary,
                   status, dedupe_key, details_json, requires_human, created_at, updated_at, resolved_at, resolution_notes)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (itype, sev, risk, vid, None, desc, desc, "Resolved", f"HIST-{i}", "{}", 0,
             ts(created), ts(resolved), ts(resolved), "Resolved (simulated history)."),
        )
    for i, outcome in enumerate(["Success"] * 6 + ["Blocked", "Awaiting manager decision"]):
        when = base_now - timedelta(days=6 - i * 0.7)
        conn.execute(
            """INSERT INTO agent_actions(run_id, incident_id, action_type, target, rule_id, reasoning,
                   requires_approval, outcome, details, verified, created_at)
               VALUES (NULL, NULL, ?, ?, 'R-RSK-1', 'Simulated history entry.', ?, ?, 'Simulated history.', 1, ?)""",
            ("REASSIGN_BOOKING" if outcome != "Awaiting manager decision" else "PROPOSE_REASSIGNMENT",
             f"HIST-BK-{900 + i}", 1 if outcome.startswith("Awaiting") else 0, outcome, ts(when)),
        )

    # Derive vehicle statuses from the bookings we just created.
    from services import fleet_monitor
    fleet_monitor.sync_statuses(conn, base_now)
    db.audit(conn, "system", "DEMO_DATA_SEEDED", "system", "seed",
             "Fictional demo fleet, customers and bookings created (SIMULATED).")
    conn.commit()
