"""
Simulation controls. EVERYTHING here is SIMULATED - no real vehicle is tracked.

* advance_time()       moves the simulation clock; rentals drift, returns happen, pickups start
* telemetry_update()   a small telemetry refresh without moving the clock
* scenario functions   inject one realistic problem; each refuses to run twice while its
                       previous injection is still unresolved (no uncontrolled duplicates)
* run_scenario()       inject + immediately run the agent so the judges see the full loop
"""
import random
from datetime import timedelta

import config
from database import db
from services import agent, fleet_monitor

SCENARIOS = {
    "overdue": "Simulate Overdue Return",
    "low_level": "Simulate Low Battery / Fuel",
    "service": "Simulate Service Due",
    "damage": "Simulate Damage Dispute",
    "immobilise": "Simulate Vehicle Immobilisation",
}


def _rng(conn, salt=0):
    return random.Random(config.CFG["sim_seed"] + int(db.get_now(conn).timestamp()) + salt)


def _jitter(rng, value, spread=0.0008):
    return value + rng.uniform(-spread, spread)


# --------------------------------------------------------------------------
# Telemetry + clock
# --------------------------------------------------------------------------
def telemetry_update(conn, hours=0.25):
    """Refresh simulated telemetry: rented cars burn fuel/charge and move a little."""
    now = db.get_now(conn)
    rng = _rng(conn, 1)
    changed = 0
    for v in fleet_monitor.list_vehicles(conn):
        lat, lon, lvl = v["latitude"], v["longitude"], v["level_pct"]
        rented = v["status"] in ("On Rental", "Overdue")
        if rented:
            rate = 1.6 if v["fuel_type"] == "Electric" else 1.2           # % per hour (simulated)
            lvl = max(0.0, lvl - rate * hours * rng.uniform(0.7, 1.4) * 4)  # x4: visible change for a short demo tick
            lat, lon = _jitter(rng, lat, 0.01), _jitter(rng, lon, 0.01)
            loc = "En route (simulated)"
        else:
            lat, lon = _jitter(rng, lat, 0.0002), _jitter(rng, lon, 0.0002)
            loc = v["location_name"] if v["status"] != "On Rental" else "En route (simulated)"
            if "parked" not in (loc or ""):
                loc = f"{v['branch']} (parked)"
        conn.execute("UPDATE vehicles SET latitude=?, longitude=?, level_pct=?, location_name=?, last_telemetry_at=? "
                     "WHERE vehicle_id=?", (lat, lon, round(lvl, 1), loc, db.fmt(now), v["vehicle_id"]))
        changed += 1
    db.audit(conn, "simulator", "TELEMETRY_UPDATE", "fleet", "all", f"Simulated telemetry refreshed for {changed} vehicles.")
    conn.commit()
    return {"ok": True, "message": f"Simulated telemetry refreshed for {changed} vehicles."}


def advance_time(conn, minutes, run_agent=True):
    """Move the simulation clock, process returns/pickups, drift telemetry, optionally run the agent."""
    old = db.get_now(conn)
    new = old + timedelta(minutes=minutes)
    db.set_now(conn, new)
    rng = _rng(conn, 2)
    returned, started = [], []

    # Returns: an active rental comes back at expected return + its simulated delay
    for b in db.q(conn, "SELECT * FROM bookings WHERE status='Active' ORDER BY expected_return_at"):
        back_at = db.parse(b["expected_return_at"]) + timedelta(minutes=b["sim_delay_min"])
        if back_at <= new:
            late = b["sim_delay_min"] > config.CFG["overdue_grace_min"]
            conn.execute("UPDATE bookings SET status='Completed', actual_return_at=?, return_status=? WHERE booking_id=?",
                         (db.fmt(back_at), "Returned Late" if late else "Returned On Time", b["booking_id"]))
            v = fleet_monitor.get_vehicle(conn, b["vehicle_id"])
            updates = {"location_name": f"{v['branch']} (parked)", "current_booking_id": None}
            if rng.random() < config.CFG["sim_damage_probability"] and v["damage_status"] == "None":
                updates.update(damage_status="Minor", damage_booking_id=b["booking_id"],
                               inspection_notes="Return inspection (simulated): small scratch on rear bumper.")
            conn.execute(f"UPDATE vehicles SET {', '.join(k + '=?' for k in updates)} WHERE vehicle_id=?",
                         (*updates.values(), b["vehicle_id"]))
            db.audit(conn, "simulator", "VEHICLE_RETURNED", "booking", b["booking_id"],
                     f"{b['vehicle_id']} returned {db.fmt(back_at)}" + (" (late)" if late else ""))
            returned.append(b["booking_id"])

    # Pickups: a confirmed booking starts if its vehicle is actually free and fit
    fleet_monitor.sync_statuses(conn, new)
    for b in db.q(conn, "SELECT * FROM bookings WHERE status='Confirmed' ORDER BY pickup_at"):
        if db.parse(b["pickup_at"]) > new:
            continue
        v = fleet_monitor.get_vehicle(conn, b["vehicle_id"])
        busy = conn.execute("SELECT 1 FROM bookings WHERE vehicle_id=? AND status='Active'", (b["vehicle_id"],)).fetchone()
        if busy or fleet_monitor.hard_issues(v, new) or v["level_pct"] < fleet_monitor.min_level_for(v):
            continue                                   # stays Confirmed -> agent sees it as at risk
        conn.execute("UPDATE bookings SET status='Active' WHERE booking_id=?", (b["booking_id"],))
        conn.execute("UPDATE vehicles SET current_booking_id=? WHERE vehicle_id=?", (b["booking_id"], b["vehicle_id"]))
        started.append(b["booking_id"])
    conn.commit()
    telemetry_update(conn, hours=minutes / 60)         # fuel burn + movement (also stamps last_telemetry_at)
    fleet_monitor.sync_statuses(conn, new)
    conn.commit()
    msg = f"Clock advanced {minutes} min to {db.fmt(new)}. Returned: {len(returned)}, started: {len(started)}."
    result = {"ok": True, "message": msg, "returned": returned, "started": started}
    if run_agent:
        result["agent"] = agent.run_agent(conn, trigger=f"time +{minutes}m")
    return result


# --------------------------------------------------------------------------
# Scenario helpers
# --------------------------------------------------------------------------
def _scn_key(name):
    return f"scn_{name}"


def _get_target(conn, name):
    row = conn.execute("SELECT value FROM sim_state WHERE key=?", (_scn_key(name),)).fetchone()
    return row["value"] if row else None


def _set_target(conn, name, target):
    conn.execute("INSERT INTO sim_state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (_scn_key(name), target))


def _next_booking_h(conn, vehicle_id, now):
    r = conn.execute("SELECT MIN(pickup_at) AS p FROM bookings WHERE vehicle_id=? AND status='Confirmed' AND pickup_at>?",
                     (vehicle_id, db.fmt(now))).fetchone()
    return None if not r or not r["p"] else (db.parse(r["p"]) - now).total_seconds() / 3600


def _scenario_active(conn, name, now):
    """Is the previously injected problem for this scenario still unresolved?"""
    t = _get_target(conn, name)
    if not t:
        return None
    if name == "overdue":
        b = db.q1(conn, "SELECT * FROM bookings WHERE booking_id=?", (t,))
        return t if b and b["status"] == "Active" else None
    v = fleet_monitor.get_vehicle(conn, t)
    if not v:
        return None
    if name == "low_level":
        return t if v["level_pct"] < config.CFG["low_level_pct"] else None
    if name == "service":
        return t if fleet_monitor.service_status_for(v["service_due_date"], now) == "Overdue" else None
    if name == "damage":
        return t if v["damage_status"] in ("Disputed", "Major") else None
    if name == "immobilise":
        return t if v["status"] == "Immobilised" else None
    return None


def _candidates(conn, now, extra_ok=lambda v: True):
    """Healthy vehicles ranked: ones with a pickup soon first (so reassignment is visible in the demo)."""
    out = []
    for v in fleet_monitor.list_vehicles(conn):
        if v["status"] in config.BLOCKED_STATUSES or v["damage_status"] != "None" or not extra_ok(v):
            continue
        h = _next_booking_h(conn, v["vehicle_id"], now)
        in_horizon = h is not None and 0 <= h <= config.CFG["upcoming_horizon_h"]
        out.append((0 if in_horizon else 1, h if h is not None else 999, v["vehicle_id"], v))
    out.sort(key=lambda t: t[:3])
    return [t[3] for t in out]


def _blocked(name, target):
    return {"ok": False, "message": f"'{SCENARIOS[name]}' is already active on {target}. Run the agent or resolve it "
                                    f"first - no duplicate was created."}


def scenario_overdue(conn):
    now = db.get_now(conn)
    if (t := _scenario_active(conn, "overdue", now)):
        return _blocked("overdue", t)
    best = None
    for b in db.q(conn, "SELECT * FROM bookings WHERE status='Active'"):
        if now <= db.parse(b["expected_return_at"]) + timedelta(minutes=config.CFG["overdue_grace_min"]):
            nxt = _next_booking_h(conn, b["vehicle_id"], now)
            key = (nxt is None, nxt if nxt is not None else 999)
            if best is None or key < best[0]:
                best = (key, b)
    if not best:
        return {"ok": False, "message": "No on-time active rental available to make overdue."}
    b = best[1]
    due = now - timedelta(minutes=95)
    conn.execute("UPDATE bookings SET expected_return_at=?, duration_hours=?, sim_delay_min=600 WHERE booking_id=?",
                 (db.fmt(due), round((due - db.parse(b["pickup_at"])).total_seconds() / 3600, 1), b["booking_id"]))
    _set_target(conn, "overdue", b["booking_id"])
    db.audit(conn, "simulator", "SCENARIO_OVERDUE", "booking", b["booking_id"],
             "Renter missed the return time and is not responding (SIMULATED).")
    conn.commit()
    return {"ok": True, "message": f"{b['booking_id']} on {b['vehicle_id']} is now 95 minutes overdue (simulated)."}


def scenario_low_level(conn):
    now = db.get_now(conn)
    if (t := _scenario_active(conn, "low_level", now)):
        return _blocked("low_level", t)
    cands = _candidates(conn, now, lambda v: v["level_pct"] >= config.CFG["low_level_pct"] and v["status"] not in ("On Rental", "Overdue"))
    if not cands:
        return {"ok": False, "message": "No suitable vehicle available."}
    v = cands[0]
    conn.execute("UPDATE vehicles SET level_pct=6, last_telemetry_at=? WHERE vehicle_id=?", (db.fmt(now), v["vehicle_id"]))
    _set_target(conn, "low_level", v["vehicle_id"])
    db.audit(conn, "simulator", "SCENARIO_LOW_LEVEL", "vehicle", v["vehicle_id"], "Level dropped to 6% (SIMULATED).")
    conn.commit()
    word = fleet_monitor.level_word(v)
    return {"ok": True, "message": f"{v['vehicle_id']} {word} dropped to 6% (simulated)."}


def scenario_service(conn):
    now = db.get_now(conn)
    if (t := _scenario_active(conn, "service", now)):
        return _blocked("service", t)
    cands = _candidates(conn, now, lambda v: fleet_monitor.service_status_for(v["service_due_date"], now) != "Overdue"
                        and v["status"] in ("Available", "Booked"))
    if not cands:
        return {"ok": False, "message": "No suitable vehicle available."}
    v = cands[0]
    due = (now - timedelta(days=2)).strftime(config.DATE_FMT)
    conn.execute("UPDATE vehicles SET service_due_date=?, service_status='Overdue' WHERE vehicle_id=?", (due, v["vehicle_id"]))
    _set_target(conn, "service", v["vehicle_id"])
    db.audit(conn, "simulator", "SCENARIO_SERVICE", "vehicle", v["vehicle_id"], f"Service due date moved to {due} (SIMULATED).")
    conn.commit()
    return {"ok": True, "message": f"{v['vehicle_id']} service is now 2 days overdue (simulated)."}


def scenario_damage(conn):
    now = db.get_now(conn)
    if (t := _scenario_active(conn, "damage", now)):
        return _blocked("damage", t)
    cands = _candidates(conn, now, lambda v: v["status"] in ("Available", "Booked"))
    for v in cands:
        last = db.q1(conn, "SELECT booking_id FROM bookings WHERE vehicle_id=? AND status='Completed' ORDER BY actual_return_at DESC",
                     (v["vehicle_id"],))
        if not last:
            continue
        notes = ("Return inspection (simulated): 12 cm scratch on left rear door. Customer states the scratch was "
                 "already there at pickup; the pickup photos are inconclusive (conflicting reports).")
        conn.execute("UPDATE vehicles SET damage_status='Disputed', damage_booking_id=?, inspection_notes=? WHERE vehicle_id=?",
                     (last["booking_id"], notes, v["vehicle_id"]))
        _set_target(conn, "damage", v["vehicle_id"])
        db.audit(conn, "simulator", "SCENARIO_DAMAGE", "vehicle", v["vehicle_id"], f"Disputed damage on return of {last['booking_id']} (SIMULATED).")
        conn.commit()
        return {"ok": True, "message": f"Damage dispute raised on {v['vehicle_id']} for booking {last['booking_id']} (simulated)."}
    return {"ok": False, "message": "No suitable vehicle available."}


def scenario_immobilise(conn):
    now = db.get_now(conn)
    if (t := _scenario_active(conn, "immobilise", now)):
        return _blocked("immobilise", t)
    cands = _candidates(conn, now, lambda v: v["status"] in ("On Rental", "Available", "Booked"))
    cands.sort(key=lambda v: v["status"] != "On Rental")
    if not cands:
        return {"ok": False, "message": "No suitable vehicle available."}
    v = cands[0]
    reason = "Simulated tamper / geofence alert: vehicle left the permitted area and the tracker was disconnected."
    conn.execute("UPDATE vehicles SET status='Immobilised', status_reason=?, inspection_notes=? WHERE vehicle_id=?",
                 (reason, "Telemetry (simulated): GPS lost for 18 minutes, then ignition cut-off requested.", v["vehicle_id"]))
    _set_target(conn, "immobilise", v["vehicle_id"])
    db.audit(conn, "simulator", "SCENARIO_IMMOBILISE", "vehicle", v["vehicle_id"], reason)
    conn.commit()
    return {"ok": True, "message": f"{v['vehicle_id']} is now immobilised (simulated)."}


_SCENARIO_FUNCS = {"overdue": scenario_overdue, "low_level": scenario_low_level, "service": scenario_service,
                   "damage": scenario_damage, "immobilise": scenario_immobilise}


def run_scenario(conn, name, run_agent=True):
    """Inject one scenario and (by default) run the agent so the response is visible immediately."""
    if name not in _SCENARIO_FUNCS:
        return {"ok": False, "message": f"Unknown scenario {name}"}
    result = _SCENARIO_FUNCS[name](conn)
    if result["ok"] and run_agent:
        result["agent"] = agent.run_agent(conn, trigger=SCENARIOS[name])
    return result


def refuel(conn, vehicle_id, actor="operator"):
    """Simulate a refuel/charge task being completed (puts the level back to 90%)."""
    v = fleet_monitor.get_vehicle(conn, vehicle_id)
    if not v:
        return {"ok": False, "message": "Vehicle not found."}
    conn.execute("UPDATE vehicles SET level_pct=90, last_telemetry_at=? WHERE vehicle_id=?",
                 (db.fmt(db.get_now(conn)), vehicle_id))
    db.audit(conn, actor, "SIM_REFUEL", "vehicle", vehicle_id, "Simulated refuel/charge to 90%.")
    conn.commit()
    return {"ok": True, "message": f"{vehicle_id} {fleet_monitor.level_word(v)} set to 90% (simulated)."}
