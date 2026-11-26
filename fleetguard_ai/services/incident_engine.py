"""
Incident engine: turns raw bookings + telemetry into classified, scored incidents.

Each detect_* function is small, read-only and deterministic, so it is easy to
test. detect_all() runs them all, scores every candidate with the risk engine
and returns them sorted by risk (highest first).

Every candidate has a `dedupe_key` that identifies the *situation* (for example
"OVERDUE:BK-1005"). The agent uses it so that running twice on the same
situation updates one incident instead of creating duplicates.
"""
from dataclasses import dataclass, field
from datetime import timedelta

import config
from database import db
from services import booking_engine, fleet_monitor, risk_engine

T_OVERDUE = "Overdue Return"
T_LOW = "Low Battery/Fuel"
T_SERVICE = "Service Overdue"
T_UNSAFE = "Unsafe Vehicle"
T_IMMOBILISED = "Vehicle Immobilised"
T_DAMAGE = "Damage Reported"
T_CONFLICT = "Booking Conflict"
T_AT_RISK = "Booking At Risk"
ALL_TYPES = [T_OVERDUE, T_LOW, T_SERVICE, T_UNSAFE, T_IMMOBILISED, T_DAMAGE, T_CONFLICT, T_AT_RISK]


@dataclass
class Candidate:
    type: str
    base_severity: str
    vehicle_id: str
    booking_id: str
    description: str
    dedupe_key: str
    safety_flag: bool = False
    damage_unresolved: bool = False
    overdue_minutes: int = 0
    affected_bookings: list = field(default_factory=list)
    soonest_pickup_h: float = None
    requires_human: bool = False
    details: dict = field(default_factory=dict)
    # filled by scoring
    score: float = 0.0
    severity: str = ""
    breakdown: dict = field(default_factory=dict)


def _hours_until(ts, now):
    return (db.parse(ts) - now).total_seconds() / 3600


def _affected_by_vehicle(conn, vehicle_id, now, within_h=None, exclude=None):
    """Confirmed upcoming bookings on this vehicle that start within the monitoring horizon."""
    within_h = within_h or config.CFG["upcoming_horizon_h"]
    out = []
    for b in db.q(conn, "SELECT * FROM bookings WHERE vehicle_id=? AND status='Confirmed' ORDER BY pickup_at", (vehicle_id,)):
        if exclude and b["booking_id"] == exclude:
            continue
        h = _hours_until(b["pickup_at"], now)
        if h <= within_h:
            out.append(b)
    return out


def _impact(candidate, bookings, now):
    candidate.affected_bookings = [b["booking_id"] for b in bookings]
    if bookings:
        candidate.soonest_pickup_h = min(_hours_until(b["pickup_at"], now) for b in bookings)


# --------------------------------------------------------------------------
# Detectors
# --------------------------------------------------------------------------
def detect_overdue(conn, now):
    """Active rentals past expected return + grace period."""
    out = []
    grace = timedelta(minutes=config.CFG["overdue_grace_min"])
    ext = timedelta(hours=config.CFG["overdue_assumed_extension_h"])
    buf = timedelta(minutes=config.CFG["turnaround_buffer_min"])
    for b in db.q(conn, """SELECT b.*, c.name AS customer_name, c.phone FROM bookings b
                           JOIN customers c ON c.customer_id=b.customer_id
                           WHERE b.status='Active' AND b.actual_return_at IS NULL"""):
        due = db.parse(b["expected_return_at"])
        if now <= due + grace:
            continue
        minutes = int((now - due).total_seconds() // 60)
        # Base severity by lateness: <1h Low, <3h Medium, <12h High, else Critical
        sev = "Low" if minutes < 60 else "Medium" if minutes < 180 else "High" if minutes < 720 else "Critical"
        free_at = now + ext
        affected = [x for x in db.q(conn, "SELECT * FROM bookings WHERE vehicle_id=? AND status='Confirmed' ORDER BY pickup_at",
                                    (b["vehicle_id"],))
                    if db.parse(x["pickup_at"]) < free_at + buf]
        c = Candidate(
            T_OVERDUE, sev, b["vehicle_id"], b["booking_id"],
            f"Booking {b['booking_id']} ({b['customer_name']}) is {minutes // 60}h {minutes % 60:02d}m overdue on {b['vehicle_id']}.",
            f"OVERDUE:{b['booking_id']}", overdue_minutes=minutes,
            details={"customer": b["customer_name"], "phone": b["phone"], "expected_return_at": b["expected_return_at"]},
        )
        _impact(c, affected, now)
        out.append(c)
    return out


def detect_low_level(conn, now):
    """Low / critically low battery or fuel."""
    out = []
    for v in fleet_monitor.list_vehicles(conn):
        lvl = v["level_pct"]
        if lvl >= config.CFG["low_level_pct"]:
            continue
        word = fleet_monitor.level_word(v)
        rented = v["status"] in ("On Rental", "Overdue")
        if lvl < config.CFG["critical_level_pct"]:
            sev = "Critical" if (rented and lvl < 5) else "High"
            label = "critically low"
        else:
            sev, label = "Medium", "low"
        c = Candidate(
            T_LOW, sev, v["vehicle_id"], v["current_booking_id"],
            f"{v['vehicle_id']} ({v['model']}) has {label} {word}: {lvl:.0f}% "
            f"(threshold {config.CFG['low_level_pct']}%, critical {config.CFG['critical_level_pct']}%).",
            f"LOW_LEVEL:{v['vehicle_id']}", details={"level_pct": lvl, "rented": rented},
        )
        _impact(c, _affected_by_vehicle(conn, v["vehicle_id"], now), now)
        out.append(c)
    return out


def detect_service_overdue(conn, now):
    out = []
    for v in fleet_monitor.list_vehicles(conn):
        if fleet_monitor.service_status_for(v["service_due_date"], now) != "Overdue":
            continue
        days = (now.date() - db.parse(v["service_due_date"] + " 00:00:00").date()).days
        rented = v["status"] in ("On Rental", "Overdue")
        sev = "High" if (days > 30 or rented) else "Medium"
        c = Candidate(
            T_SERVICE, sev, v["vehicle_id"], v["current_booking_id"],
            f"{v['vehicle_id']} ({v['model']}) service was due {v['service_due_date']} ({days} day(s) overdue).",
            f"SERVICE:{v['vehicle_id']}", details={"days_overdue": days, "rented": rented},
        )
        _impact(c, _affected_by_vehicle(conn, v["vehicle_id"], now), now)
        out.append(c)
    return out


def detect_unsafe(conn, now):
    """Unsafe status or failed inspection (damage-based cases are covered by detect_damage)."""
    out = []
    for v in fleet_monitor.list_vehicles(conn):
        if v["damage_status"] in ("Major", "Disputed"):
            continue
        if not (v["status"] == "Unsafe" or v["safety_inspection_status"] == "Failed"):
            continue
        rented = bool(v["current_booking_id"])
        c = Candidate(
            T_UNSAFE, "Critical" if rented else "High", v["vehicle_id"], v["current_booking_id"],
            f"{v['vehicle_id']} ({v['model']}) is unsafe: inspection {v['safety_inspection_status']}, "
            f"status {v['status']}. {v['inspection_notes'] or ''}".strip(),
            f"UNSAFE:{v['vehicle_id']}", safety_flag=True, requires_human=True,
            details={"rented": rented, "notes": v["inspection_notes"]},
        )
        _impact(c, _affected_by_vehicle(conn, v["vehicle_id"], now), now)
        out.append(c)
    return out


def detect_immobilised(conn, now):
    out = []
    for v in fleet_monitor.list_vehicles(conn):
        if v["status"] != "Immobilised":
            continue
        rented = bool(v["current_booking_id"])
        c = Candidate(
            T_IMMOBILISED, "Critical" if rented else "High", v["vehicle_id"], v["current_booking_id"],
            f"{v['vehicle_id']} ({v['model']}) is immobilised. Reason: {v['status_reason'] or 'not recorded'}.",
            f"IMMOBILISED:{v['vehicle_id']}", safety_flag=True, requires_human=True,
            details={"rented": rented, "reason": v["status_reason"]},
        )
        _impact(c, _affected_by_vehicle(conn, v["vehicle_id"], now), now)
        out.append(c)
    return out


def detect_damage(conn, now):
    """Unresolved damage reported at return: Minor / Major / Disputed."""
    out = []
    for v in fleet_monitor.list_vehicles(conn):
        d = v["damage_status"]
        if d not in ("Minor", "Major", "Disputed"):
            continue
        sev = {"Minor": "Medium", "Major": "High", "Disputed": "High"}[d]
        c = Candidate(
            T_DAMAGE, sev, v["vehicle_id"], v["damage_booking_id"],
            f"{d} damage reported on {v['vehicle_id']} ({v['model']})"
            f"{' at return of ' + v['damage_booking_id'] if v['damage_booking_id'] else ''}.",
            f"DAMAGE:{v['vehicle_id']}:{d}:{v['damage_booking_id']}",
            safety_flag=(d == "Major"), damage_unresolved=True, requires_human=True,
            details={"damage_status": d, "notes": v["inspection_notes"]},
        )
        _impact(c, _affected_by_vehicle(conn, v["vehicle_id"], now), now)
        out.append(c)
    return out


def detect_booking_conflicts(conn, now):
    """Two live bookings on the same vehicle with overlapping times (data-integrity problem)."""
    out = []
    by_vehicle = {}
    for b in db.q(conn, "SELECT * FROM bookings WHERE status IN ('Confirmed','Active') ORDER BY created_at, booking_id"):
        by_vehicle.setdefault(b["vehicle_id"], []).append(b)
    for vid, items in by_vehicle.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i], items[j]            # b was created later
                if db.parse(a["pickup_at"]) < db.parse(b["expected_return_at"]) and \
                        db.parse(b["pickup_at"]) < db.parse(a["expected_return_at"]):
                    if b["status"] != "Confirmed":
                        continue
                    c = Candidate(
                        T_CONFLICT, "High", vid, b["booking_id"],
                        f"Bookings {a['booking_id']} and {b['booking_id']} overlap on {vid}.",
                        f"CONFLICT:{b['booking_id']}:{a['booking_id']}",
                        details={"other_booking": a["booking_id"]},
                    )
                    _impact(c, [b], now)
                    out.append(c)
    return out


def detect_bookings_at_risk(conn, now):
    """Confirmed bookings starting soon on a vehicle that cannot be handed over."""
    out = []
    horizon = config.CFG["upcoming_horizon_h"]
    for b in db.q(conn, """SELECT b.*, c.name AS customer_name FROM bookings b
                           JOIN customers c ON c.customer_id=b.customer_id
                           WHERE b.status='Confirmed' ORDER BY b.pickup_at"""):
        h = _hours_until(b["pickup_at"], now)
        if h > horizon or h < -24:
            continue
        v = fleet_monitor.get_vehicle(conn, b["vehicle_id"])
        reasons, cause, blocker = [], "vehicle", None
        issues = fleet_monitor.hard_issues(v, now)
        reasons += issues
        # A vehicle still out on rental is expected to be refuelled before return (only a critical level matters);
        # a parked vehicle must meet the handover minimum.
        rented = v["status"] in ("On Rental", "Overdue")
        limit = config.CFG["critical_level_pct"] if rented else fleet_monitor.min_level_for(v)
        if v["level_pct"] < limit:
            reasons.append(f"{fleet_monitor.level_word(v)} too low for handover ({v['level_pct']:.0f}%, minimum {limit}%)")
        pickup = db.parse(b["pickup_at"])
        for x in booking_engine.find_conflicts(conn, v["vehicle_id"], pickup, db.parse(b["expected_return_at"]),
                                               exclude_booking_id=b["booking_id"], now=now):
            if x["status"] == "Active":
                cause, blocker = "overdue previous rental", x["booking_id"]
                late = (now - db.parse(x["expected_return_at"])).total_seconds() / 60
                reasons.append(f"previous rental {x['booking_id']} has not been returned"
                               + (f" ({int(late)} min late)" if late > 0 else ""))
        if not reasons:
            continue
        sev = "High" if h <= 3 else "Medium" if h <= 12 else "Low"
        safety = v["status"] in ("Unsafe", "Immobilised") or v["safety_inspection_status"] == "Failed"
        c = Candidate(
            T_AT_RISK, sev, v["vehicle_id"], b["booking_id"],
            f"Booking {b['booking_id']} ({b['customer_name']}) starts in {max(h, 0):.1f}h on {v['vehicle_id']} but: "
            + "; ".join(reasons) + ".",
            f"AT_RISK:{b['booking_id']}:{v['vehicle_id']}", safety_flag=safety,
            details={"reasons": reasons, "cause": cause, "blocking_booking": blocker, "hours_to_pickup": round(h, 1)},
        )
        _impact(c, [b], now)
        out.append(c)
    return out


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------
DETECTORS = [detect_overdue, detect_low_level, detect_service_overdue, detect_unsafe,
             detect_immobilised, detect_damage, detect_booking_conflicts, detect_bookings_at_risk]


def score_candidate(c):
    r = risk_engine.score_incident(
        c.base_severity, c.safety_flag, c.damage_unresolved, c.overdue_minutes,
        len(c.affected_bookings), c.soonest_pickup_h)
    c.score, c.severity, c.breakdown = r["score"], r["severity"], r["breakdown"]
    return c


def detect_all(conn, now=None):
    """Run every detector, score the results, sort by risk (highest first)."""
    now = now or db.get_now(conn)
    found = []
    for fn in DETECTORS:
        found.extend(fn(conn, now))
    for c in found:
        score_candidate(c)
    found.sort(key=lambda c: (-c.score, c.dedupe_key))
    return found
