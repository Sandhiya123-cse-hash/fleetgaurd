"""
FleetGuard AI - central configuration.

Everything an operator might want to tune lives here. Services read values
from CFG *at call time* (never copy them at import time) so tests and the
dashboard can change thresholds on the fly.

No secrets live in this file. Optional features (LLM summaries, real email
delivery) are switched on only through environment variables.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# SQLite file. Override with the FLEETGUARD_DB environment variable (tests do).
DB_PATH = Path(os.environ.get("FLEETGUARD_DB", BASE_DIR / "fleetguard.db"))

# All timestamps are stored as naive local "simulation clock" strings.
TIME_FMT = "%Y-%m-%d %H:%M:%S"
DATE_FMT = "%Y-%m-%d"

SIM_LABEL = "SIMULATED DATA - no real vehicles are tracked or contacted."

# --------------------------------------------------------------------------
# Tunable thresholds (read at call time: config.CFG["..."])
# --------------------------------------------------------------------------
CFG = {
    # Fuel / battery
    "low_level_pct": 20,            # below this -> "low" incident (Medium)
    "critical_level_pct": 10,       # below this -> "critical" (High) + vehicle unfit for a booking
    # Minimum charge/fuel a vehicle needs to be handed to a customer as a replacement
    "min_assign_level_pct": {"Electric": 40, "Petrol": 30, "Diesel": 30},

    # Overdue handling
    "overdue_grace_min": 15,                # no incident until this many minutes late
    "overdue_assumed_extension_h": 12,      # an overdue car is assumed busy this long from "now"

    # Booking / planning
    "upcoming_horizon_h": 36,       # bookings starting within this window are monitored
    "booked_status_window_h": 24,   # vehicle shows "Booked" if a pickup is this close
    "turnaround_buffer_min": 30,    # cleaning/check-in gap required between two bookings
    "max_booking_days": 30,
    "max_auto_pickup_shift_km": 15.0,  # replacement farther than this needs manager approval

    # Service
    "service_due_soon_days": 14,

    # Simulation
    "sim_damage_probability": 0.05,  # chance of minor damage when a car is returned
    "sim_seed": 42,
}

# Rental branches (simulated Chennai-area locations): name -> (lat, lon)
BRANCHES = {
    "Guindy Hub": (13.0067, 80.2206),
    "OMR Tech Park": (12.9010, 80.2279),
    "Anna Nagar": (13.0850, 80.2101),
    "Airport Terminal": (12.9941, 80.1709),
}

# Vehicle categories and the daily price (INR) used for sample bookings
CATEGORY_PRICE = {"Economy": 1800, "Sedan": 2600, "SUV": 3600, "Electric": 3200}
CATEGORIES = list(CATEGORY_PRICE)

# Statuses
VEHICLE_STATUSES = [
    "Available", "Booked", "On Rental", "Overdue",
    "Under Maintenance", "Unsafe", "Immobilised",
]
BLOCKED_STATUSES = ("Under Maintenance", "Unsafe", "Immobilised")   # can never be rented
LOCKED_STATUSES = ("Unsafe", "Immobilised")                         # only a human may release

# Fictional managers (assigned by escalation type)
MANAGERS = {
    "safety": "Ravi Shankar (Fleet Safety Manager)",
    "ops": "Meenakshi Iyer (Operations Manager)",
    "customer": "Farhan Ali (Customer Disputes Manager)",
}
ESCALATION_OWNER = {
    "Damage Dispute": "customer",
    "Vehicle Immobilisation": "safety",
    "Critical Safety Incident": "safety",
    "No Safe Replacement": "ops",
    "Reassignment Policy Exception": "ops",
    "Critical Incident Review": "ops",
}
ALL_MANAGERS = list(MANAGERS.values())

# --------------------------------------------------------------------------
# Optional integrations - OFF by default, configured only via environment
# --------------------------------------------------------------------------
# Real e-mail delivery (SMTP). Disabled unless FLEETGUARD_REAL_DELIVERY=1.
REAL_DELIVERY = os.environ.get("FLEETGUARD_REAL_DELIVERY", "0") == "1"
SMTP_HOST = os.environ.get("FLEETGUARD_SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("FLEETGUARD_SMTP_PORT", "587"))
SMTP_USER = os.environ.get("FLEETGUARD_SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("FLEETGUARD_SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("FLEETGUARD_SMTP_FROM", "")

# Optional LLM wording for incident summaries (never used for safety decisions).
LLM_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
LLM_MODEL = os.environ.get("FLEETGUARD_LLM_MODEL", "claude-sonnet-5-5")
