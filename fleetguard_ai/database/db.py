"""
SQLite helpers: connection, schema, simulation clock, audit log.

Time rules (important for correctness):
  * Every timestamp is stored as a naive 'YYYY-MM-DD HH:MM:SS' string.
  * The app uses a *simulation clock* stored in sim_state['now'] so the demo can
    "advance time" without waiting. Every service reads time via get_now().
  * Always compare datetimes (parse() the strings), never raw strings.
"""
import sqlite3
from datetime import datetime
from pathlib import Path

import config

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

TABLES = [
    "audit_logs", "agent_actions", "agent_runs", "escalations", "notifications",
    "incidents", "bookings", "customers", "vehicles", "sim_state",
]


# --------------------------------------------------------------------------
# Connection / schema
# --------------------------------------------------------------------------
def get_conn(path=None):
    """Open a SQLite connection that returns rows as dict-like objects."""
    conn = sqlite3.connect(str(path or config.DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn):
    """Create all tables (safe to call repeatedly)."""
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.commit()


def is_seeded(conn):
    row = conn.execute("SELECT COUNT(*) AS n FROM vehicles").fetchone()
    return row["n"] > 0


def ensure_ready(conn):
    """First-launch helper: create tables and seed demo data if the DB is empty."""
    init_db(conn)
    if not is_seeded(conn):
        from data.seed_data import seed_database
        seed_database(conn)


def reset_db(conn, seed=True):
    """Drop everything and rebuild (used by 'Reset Demo Data')."""
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    for table in TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    conn.execute("PRAGMA foreign_keys = ON")
    init_db(conn)
    if seed:
        from data.seed_data import seed_database
        seed_database(conn)


# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------
def fmt(dt):
    return dt.strftime(config.TIME_FMT)


def parse(text):
    if text is None or text == "":
        return None
    if isinstance(text, datetime):
        return text
    return datetime.strptime(text, config.TIME_FMT)


def get_now(conn):
    """Current simulation time."""
    row = conn.execute("SELECT value FROM sim_state WHERE key='now'").fetchone()
    if row is None:
        return datetime.now().replace(second=0, microsecond=0)
    return parse(row["value"])


def set_now(conn, dt):
    conn.execute(
        "INSERT INTO sim_state(key, value) VALUES('now', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (fmt(dt),),
    )


# --------------------------------------------------------------------------
# Query helpers
# --------------------------------------------------------------------------
def q(conn, sql, params=()):
    """Run a SELECT and return a list of plain dicts."""
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def q1(conn, sql, params=()):
    """Run a SELECT and return the first row as a dict (or None)."""
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None


def audit(conn, actor, event, entity_type=None, entity_id=None, details=""):
    """Append an audit-log row (never edited or deleted by the app)."""
    conn.execute(
        "INSERT INTO audit_logs(ts, actor, event, entity_type, entity_id, details) "
        "VALUES (?,?,?,?,?,?)",
        (fmt(get_now(conn)), actor, event, entity_type,
         None if entity_id is None else str(entity_id), details),
    )
