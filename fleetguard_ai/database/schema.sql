-- FleetGuard AI schema (SQLite). All timestamps are 'YYYY-MM-DD HH:MM:SS' (simulation clock).

CREATE TABLE IF NOT EXISTS sim_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vehicles (
    vehicle_id               TEXT PRIMARY KEY,
    registration             TEXT NOT NULL UNIQUE,
    category                 TEXT NOT NULL,
    model                    TEXT NOT NULL,
    fuel_type                TEXT NOT NULL CHECK (fuel_type IN ('Petrol','Diesel','Electric')),
    branch                   TEXT NOT NULL,
    location_name            TEXT,
    latitude                 REAL,
    longitude                REAL,
    level_pct                REAL NOT NULL,                -- fuel % or battery %
    status                   TEXT NOT NULL,
    status_reason            TEXT,
    service_due_date         TEXT NOT NULL,               -- YYYY-MM-DD
    service_status           TEXT NOT NULL DEFAULT 'OK',  -- OK / Due Soon / Overdue
    damage_status            TEXT NOT NULL DEFAULT 'None',-- None / Minor / Major / Disputed / Assessed
    safety_inspection_status TEXT NOT NULL DEFAULT 'Passed', -- Passed / Pending / Failed
    inspection_notes         TEXT,
    current_booking_id       TEXT,
    damage_booking_id        TEXT,
    last_telemetry_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS customers (
    customer_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    email       TEXT NOT NULL,
    phone       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bookings (
    booking_id          TEXT PRIMARY KEY,
    customer_id         INTEGER NOT NULL REFERENCES customers(customer_id),
    vehicle_id          TEXT NOT NULL REFERENCES vehicles(vehicle_id),
    original_vehicle_id TEXT,                       -- set when the booking was reassigned
    category            TEXT NOT NULL,              -- agreed category
    pickup_branch       TEXT NOT NULL,
    pickup_at           TEXT NOT NULL,
    expected_return_at  TEXT NOT NULL,
    actual_return_at    TEXT,
    return_status       TEXT NOT NULL DEFAULT 'Not Returned',
    duration_hours      REAL NOT NULL,
    status              TEXT NOT NULL CHECK (status IN ('Confirmed','Active','Completed','Cancelled')),
    price_per_day       REAL NOT NULL,
    notification_status TEXT NOT NULL DEFAULT 'None',
    reassignment_reason TEXT,
    sim_delay_min       INTEGER NOT NULL DEFAULT 0, -- SIMULATION ONLY: how late the renter will return
    notes               TEXT,
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bookings_vehicle ON bookings(vehicle_id, status);

CREATE TABLE IF NOT EXISTS incidents (
    incident_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    type             TEXT NOT NULL,
    severity         TEXT NOT NULL CHECK (severity IN ('Low','Medium','High','Critical')),
    risk_score       REAL NOT NULL,
    vehicle_id       TEXT REFERENCES vehicles(vehicle_id),
    booking_id       TEXT REFERENCES bookings(booking_id),
    description      TEXT NOT NULL,
    summary          TEXT,
    status           TEXT NOT NULL CHECK (status IN ('Open','Escalated','Resolved','Closed')),
    dedupe_key       TEXT NOT NULL,
    details_json     TEXT,
    requires_human   INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    resolved_at      TEXT,
    resolution_notes TEXT
);
CREATE INDEX IF NOT EXISTS idx_incidents_key ON incidents(dedupe_key, status);

CREATE TABLE IF NOT EXISTS notifications (
    notification_id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id      TEXT NOT NULL REFERENCES bookings(booking_id),
    customer_id     INTEGER REFERENCES customers(customer_id),
    customer_name   TEXT NOT NULL,
    type            TEXT NOT NULL,
    message         TEXT NOT NULL,
    reason          TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    delivery_status TEXT NOT NULL,
    dedupe_key      TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS escalations (
    escalation_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id        INTEGER NOT NULL REFERENCES incidents(incident_id),
    vehicle_id         TEXT,
    booking_id         TEXT,
    esc_type           TEXT NOT NULL,
    description        TEXT NOT NULL,
    severity           TEXT NOT NULL,
    risk_score         REAL NOT NULL,
    evidence           TEXT,
    recommended_action TEXT,
    proposal_json      TEXT,
    assigned_manager   TEXT NOT NULL,
    status             TEXT NOT NULL CHECK (status IN ('Pending','In Review','Resolved','Rejected')),
    manager_comments   TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    resolved_at        TEXT
);

CREATE TABLE IF NOT EXISTS agent_runs (
    run_id             INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at         TEXT NOT NULL,
    finished_at        TEXT,
    trigger            TEXT,
    vehicles_monitored INTEGER DEFAULT 0,
    incidents_detected INTEGER DEFAULT 0,
    new_incidents      INTEGER DEFAULT 0,
    actions_completed  INTEGER DEFAULT 0,
    actions_pending    INTEGER DEFAULT 0,
    actions_blocked    INTEGER DEFAULT 0,
    failures           INTEGER DEFAULT 0,
    summary            TEXT
);

CREATE TABLE IF NOT EXISTS agent_actions (
    action_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id            INTEGER,
    incident_id       INTEGER,
    action_type       TEXT NOT NULL,
    target            TEXT,
    rule_id           TEXT,
    reasoning         TEXT,
    requires_approval INTEGER NOT NULL DEFAULT 0,
    outcome           TEXT NOT NULL,
    details           TEXT,
    verified          INTEGER,                 -- 1 verified, 0 failed verification, NULL n/a
    verification_note TEXT,
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    log_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    actor       TEXT NOT NULL,
    event       TEXT NOT NULL,
    entity_type TEXT,
    entity_id   TEXT,
    details     TEXT
);
