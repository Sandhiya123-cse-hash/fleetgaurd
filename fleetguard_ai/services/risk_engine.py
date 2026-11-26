"""
Risk engine: a transparent 0-100 risk score.

HOW THE SCORE IS CALCULATED (all numbers are deliberately simple and visible):

    score = severity points
          + safety points        (+20 if the vehicle is unsafe / immobilised / failed inspection)
          + damage points        (+10 if damage is unresolved)
          + overdue points       (3 per hour overdue, capped at 15)
          + booking-impact points(6 per affected upcoming booking, capped at 15,
                                  +5 more if the soonest affected pickup is within 3 hours)
    capped to 100.

    Severity points:  Low=10  Medium=25  High=40  Critical=55

The detector gives each incident a *base severity* from its own rule. The score
can raise it (never lower it):
    score >= 70 -> Critical,  >= 50 -> High,  >= 30 -> Medium,  else Low.
    final severity = the more serious of (base severity, severity from score)

This is pure deterministic arithmetic. No LLM is involved in scoring.
"""

SEVERITIES = ["Low", "Medium", "High", "Critical"]
SEVERITY_POINTS = {"Low": 10, "Medium": 25, "High": 40, "Critical": 55}
SAFETY_POINTS = 20
DAMAGE_POINTS = 10
OVERDUE_POINTS_PER_HOUR = 3
OVERDUE_CAP = 15
IMPACT_POINTS_PER_BOOKING = 6
IMPACT_CAP = 15
URGENCY_POINTS = 5
URGENCY_WINDOW_H = 3
BANDS = [(70, "Critical"), (50, "High"), (30, "Medium"), (0, "Low")]


def severity_from_score(score):
    for threshold, name in BANDS:
        if score >= threshold:
            return name
    return "Low"


def more_serious(a, b):
    return a if SEVERITIES.index(a) >= SEVERITIES.index(b) else b


def score_incident(base_severity, safety_flag=False, damage_unresolved=False,
                   overdue_minutes=0, affected_bookings=0, soonest_pickup_h=None):
    """Return {'score', 'severity', 'breakdown'} for one incident."""
    parts = {"severity": SEVERITY_POINTS[base_severity]}
    parts["safety"] = SAFETY_POINTS if safety_flag else 0
    parts["damage"] = DAMAGE_POINTS if damage_unresolved else 0
    parts["overdue"] = min(OVERDUE_CAP, round(max(0, overdue_minutes) / 60 * OVERDUE_POINTS_PER_HOUR, 1))
    impact = min(IMPACT_CAP, affected_bookings * IMPACT_POINTS_PER_BOOKING)
    if affected_bookings and soonest_pickup_h is not None and soonest_pickup_h <= URGENCY_WINDOW_H:
        impact += URGENCY_POINTS
    parts["booking_impact"] = impact
    score = min(100.0, round(sum(parts.values()), 1))
    final = more_serious(base_severity, severity_from_score(score))
    return {"score": score, "severity": final, "breakdown": parts}
