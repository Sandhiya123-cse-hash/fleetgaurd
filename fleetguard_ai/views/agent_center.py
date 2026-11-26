"""Page 4: AI Agent Center (agent run, simulation controls, decision history)."""
import json

import pandas as pd
import streamlit as st

import config
from database import db
from services import agent, incident_engine, reporting, risk_engine, simulation
from views import ui


def _show_result(res):
    ui.flash(res["ok"], res["message"])
    if res.get("agent"):
        a = res["agent"]
        ui.flash(a["failures"] == 0, f"Agent run #{a['run_id']}: {a['incidents_detected']} situations, "
                                     f"{a['completed']} done, {a['pending']} awaiting manager, {a['blocked']} blocked.")


def render(conn):
    st.title("AI Agent Center")
    st.caption("Observe -> Analyze -> Decide -> Act -> Verify. Safety rules are deterministic code; an LLM (if enabled) only rewords summaries.")

    # ---------- controls ----------
    st.subheader("Simulation controls")
    r1 = st.columns(4)
    if r1[0].button("▶ Run Agent Now", type="primary", width="stretch"):
        a = agent.run_agent(conn, "manual")
        ui.flash(a["failures"] == 0, f"Agent run #{a['run_id']} finished: {a['new_incidents']} new incident(s), "
                                     f"{a['completed']} action(s) done, {a['pending']} awaiting manager, {a['blocked']} blocked, {a['failures']} failed.")
        st.rerun()
    if r1[1].button("⏩ Advance 15 minutes", width="stretch"):
        _show_result(simulation.advance_time(conn, 15)); st.rerun()
    if r1[2].button("⏩ Advance 1 hour", width="stretch"):
        _show_result(simulation.advance_time(conn, 60)); st.rerun()
    if r1[3].button("🔁 Reset Demo Data", width="stretch"):
        db.reset_db(conn)
        ui.flash(True, "Demo data reset. Fresh simulated fleet loaded; run the agent to begin."); st.rerun()
    r2 = st.columns(5)
    for col, (key, label) in zip(r2, simulation.SCENARIOS.items()):
        if col.button(label, key=f"scn_{key}", width="stretch"):
            _show_result(simulation.run_scenario(conn, key)); st.rerun()
    st.caption("Each scenario injects one simulated problem and then runs the agent. Clicking again while the same problem is "
               "unresolved is refused, so no duplicate incidents are created.")

    # ---------- latest run ----------
    st.subheader("Latest agent run")
    run = agent.latest_run(conn)
    if not run:
        st.info("The agent has not run yet.")
    else:
        c = st.columns(6)
        c[0].metric("Run time (sim)", (run["finished_at"] or run["started_at"])[5:16])
        c[1].metric("Vehicles monitored", run["vehicles_monitored"])
        c[2].metric("Incidents detected", run["incidents_detected"])
        c[3].metric("Actions completed", run["actions_completed"])
        c[4].metric("Awaiting approval", run["actions_pending"])
        c[5].metric("Failures", run["failures"])
        steps = (run["summary"] or "")
        st.markdown("".join(f'<span class="fg-step">{s}</span>' for s in ["Observe", "Analyze", "Decide", "Act", "Verify"]),
                    unsafe_allow_html=True)
        st.write(steps)

    tabs = st.tabs(["Decision history", "Detected incidents (live)", "Run history", "Risk scoring rules"])

    with tabs[0]:
        acts = reporting.df(conn, """SELECT action_id, created_at, incident_id, action_type, target, rule_id, outcome,
                                            verified, verification_note, reasoning, details
                                     FROM agent_actions WHERE run_id IS NOT NULL ORDER BY action_id DESC LIMIT 100""")
        if not acts.empty:
            acts["verified"] = acts["verified"].map({1: "Yes", 0: "FAILED"}).fillna("-")
            acts["incident_id"] = acts["incident_id"].map(lambda i: "-" if pd.isna(i) else f"INC-{int(i):04d}")
        ui.table(acts, height=380)
        if not acts.empty:
            pick = st.selectbox("Explain a decision", acts["action_id"].tolist(),
                                format_func=lambda i: f"#{i} {acts.set_index('action_id').loc[i, 'action_type']} {acts.set_index('action_id').loc[i, 'target']}")
            row = acts.set_index("action_id").loc[pick]
            st.markdown(f"**Rule {row['rule_id']} - why this action was selected**")
            st.text(row["reasoning"])
            st.caption(f"Outcome: {row['outcome']}. Verification: {row['verification_note'] or 'n/a'}")

    with tabs[1]:
        live = incident_engine.detect_all(conn)
        if not live:
            st.success("No situations detected.")
        for c in live:
            with st.expander(f"{c.severity} | risk {c.score:.0f} | {c.type} | {c.vehicle_id}"):
                st.write(c.description)
                st.caption("Risk breakdown: " + ", ".join(f"{k} {v}" for k, v in c.breakdown.items() if v))
                if c.affected_bookings:
                    st.caption("Affects bookings: " + ", ".join(c.affected_bookings))

    with tabs[2]:
        runs = reporting.df(conn, "SELECT run_id, started_at, trigger, vehicles_monitored, incidents_detected, new_incidents, "
                                  "actions_completed, actions_pending, actions_blocked, failures FROM agent_runs ORDER BY run_id DESC LIMIT 30")
        ui.table(runs)

    with tabs[3]:
        st.markdown("**Transparent risk score (0-100)** - `services/risk_engine.py`")
        st.table(pd.DataFrame([
            {"Factor": "Severity", "Points": f"Low {risk_engine.SEVERITY_POINTS['Low']} / Medium {risk_engine.SEVERITY_POINTS['Medium']} / High {risk_engine.SEVERITY_POINTS['High']} / Critical {risk_engine.SEVERITY_POINTS['Critical']}"},
            {"Factor": "Safety status unsafe/immobilised", "Points": f"+{risk_engine.SAFETY_POINTS}"},
            {"Factor": "Unresolved damage", "Points": f"+{risk_engine.DAMAGE_POINTS}"},
            {"Factor": "Overdue duration", "Points": f"{risk_engine.OVERDUE_POINTS_PER_HOUR}/hour, max {risk_engine.OVERDUE_CAP}"},
            {"Factor": "Booking impact", "Points": f"{risk_engine.IMPACT_POINTS_PER_BOOKING} per affected booking (max {risk_engine.IMPACT_CAP}), +{risk_engine.URGENCY_POINTS} if pickup within {risk_engine.URGENCY_WINDOW_H}h"},
            {"Factor": "Final severity", "Points": "score >= 70 Critical, >= 50 High, >= 30 Medium, else Low (never lower than the rule's base severity)"},
        ]))
        st.markdown("**Thresholds (config.py)**")
        st.json({k: v for k, v in config.CFG.items() if k not in ("sim_seed",)})
        st.markdown("**What the agent can never do on its own:** resolve a damage dispute, lift an immobilisation, "
                    "return an unsafe/blocked vehicle to service, approve a policy exception, or reassign to an unsafe, "
                    "immobilised or maintenance vehicle.")
