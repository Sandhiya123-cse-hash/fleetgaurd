"""Shared pytest fixtures: every test gets its own throw-away SQLite database with FIXED demo time."""
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest

import config
from database import db
from data.seed_data import seed_database

BASE_NOW = datetime(2026, 10, 12, 9, 0, 0)


@pytest.fixture()
def conn(tmp_path):
    c = db.get_conn(tmp_path / "test.db")
    db.init_db(c)
    seed_database(c, base_now=BASE_NOW)
    yield c
    c.close()


@pytest.fixture()
def empty_conn(tmp_path):
    c = db.get_conn(tmp_path / "empty.db")
    db.init_db(c)
    db.set_now(c, BASE_NOW)
    c.commit()
    yield c
    c.close()


def make_all_unavailable(conn, except_ids=()):
    """Helper: put every vehicle (except some) under maintenance so no replacement exists."""
    for v in db.q(conn, "SELECT vehicle_id FROM vehicles"):
        if v["vehicle_id"] not in except_ids:
            conn.execute("UPDATE vehicles SET status='Under Maintenance' WHERE vehicle_id=?", (v["vehicle_id"],))
    conn.commit()
