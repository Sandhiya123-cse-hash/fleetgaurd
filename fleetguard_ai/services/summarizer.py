"""
Natural-language incident summaries and recommended remediation.

The default (and always-available) implementation is rule/template based, so the
app works offline with no API key. If ANTHROPIC_API_KEY is set AND the optional
`anthropic` package is installed, the wording of a summary may be polished by an
LLM. The LLM only rewrites text. It never decides, scores, authorises, or touches
safety checks - those stay in deterministic code.
"""
import config
from services import incident_engine as ie

RECOMMENDATIONS = {
    ie.T_OVERDUE: "Contact the renter now. If there is no response within 60 minutes, escalate to the manager "
                  "and keep the next booking on a replacement vehicle.",
    ie.T_LOW: "Dispatch a refuel/charge task, or ask the renter to refuel/charge at the nearest station. "
              "Do not hand this vehicle over until it is above the minimum level.",
    ie.T_SERVICE: "Take the vehicle out of rotation and schedule the workshop service; move upcoming bookings to other vehicles.",
    ie.T_UNSAFE: "Keep the vehicle locked out of service, move upcoming bookings, and have the safety manager re-inspect it.",
    ie.T_IMMOBILISED: "Manager must review the immobilisation reason, contact the renter if rented, and decide on recovery or release.",
    ie.T_DAMAGE: "Preserve inspection evidence, hold the vehicle for inspection, and have a manager decide liability.",
    ie.T_CONFLICT: "Move the later booking to a free vehicle; never keep two bookings on one vehicle.",
    ie.T_AT_RISK: "Find a safe replacement for the full booking period and tell the customer; escalate if none exists.",
}


def recommendation(incident_type):
    return RECOMMENDATIONS.get(incident_type, "Review the incident and decide on a next step.")


def _template(inc):
    affected = inc.get("affected_bookings") or []
    parts = [
        f"[{inc['severity']} | risk {inc['risk_score']:.0f}/100] {inc['description']}",
    ]
    if affected:
        parts.append(f"This affects upcoming booking(s): {', '.join(affected)}.")
    parts.append("Recommended: " + recommendation(inc["type"]))
    return " ".join(parts)


def incident_summary(inc):
    """inc: dict with type, severity, risk_score, description, affected_bookings. Returns (text, source)."""
    text = _template(inc)
    if config.LLM_API_KEY:
        polished = _llm_polish(text)
        if polished:
            return polished, "LLM-polished"
    return text, "template"


def _llm_polish(text):
    """Optional wording polish. Returns None on any problem so the template is used."""
    try:
        import anthropic  # optional dependency
        client = anthropic.Anthropic(api_key=config.LLM_API_KEY)
        msg = client.messages.create(
            model=config.LLM_MODEL, max_tokens=250,
            messages=[{"role": "user", "content":
                       "Rewrite this fleet incident note in two clear sentences for a manager. Keep every fact, "
                       "number and ID exactly; add nothing:\n" + text}],
        )
        out = "".join(getattr(b, "text", "") for b in msg.content).strip()
        return out or None
    except Exception:
        return None
