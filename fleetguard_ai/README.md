# FleetGuard AI - Autonomous Vehicle Rental Operations Agent

An AI-agent platform for a vehicle rental business. It watches **simulated** bookings and vehicle telemetry,
detects overdue / unsafe / low-fuel / service-overdue vehicles, **reassigns affected bookings** to safe replacements,
**notifies customers** (in-app simulator), and **escalates** damage disputes, immobilisations and critical safety
cases to a human manager.

> **Everything is simulated.** Vehicles, customers, locations and telemetry are fictional. No real vehicle is tracked
> and no e-mail/SMS is sent. Works fully offline with **no API key**.

---

## 1. Quick start (Windows)


Open **Command Prompt** or PowerShell inside the project folder (the one containing `app.py`):

```bat
:: 1. Create and activate a virtual environment
python -m venv venv
venv\Scripts\activate

:: 2. Install dependencies
pip install -r requirements.txt

:: 3. Launch (the database is created and seeded automatically on first launch)
streamlit run app.py
```

Your browser opens at `http://localhost:8501`. macOS/Linux: `python3 -m venv venv && source venv/bin/activate`.

**Run the tests**

```bat
python -m pytest -q
```

**Re-initialise the database manually** (optional - the app does this by itself): delete `fleetguard.db`
and restart, or press **Reset Demo Data** on the *AI Agent Center* page.

### Troubleshooting

| Problem | Fix |
|---|---|
| `'python' is not recognized` | Reinstall Python from python.org and tick **Add Python to PATH**; or try `py -m venv venv`. |
| `running scripts is disabled` when activating venv (PowerShell) | `Set-ExecutionPolicy -Scope Process RemoteSigned`, then activate again. Or use Command Prompt. |
| `'streamlit' is not recognized` | The venv is not active. Run `venv\Scripts\activate`, or use `python -m streamlit run app.py`. |
| `ModuleNotFoundError: No module named 'config'` / `database` | Run commands **from the project folder** (where `app.py` lives). |
| Port already in use | `streamlit run app.py --server.port 8502` |
| `database is locked` / odd data | Close other copies of the app, delete `fleetguard.db`, restart. |
| Wrong Streamlit version errors (`width="stretch"`) | `pip install -U "streamlit>=1.50"` |
| Browser shows a blank page | Hard refresh (Ctrl+F5); check the terminal for a Python traceback. |

---

## 2. Project structure

```
fleetguard_ai/
  app.py                    Streamlit entry point + sidebar navigation
  config.py                 Thresholds, branches, managers, optional integrations (no secrets)
  requirements.txt  pytest.ini  .streamlit/config.toml
  data/seed_data.py         Fictional fleet (24 vehicles), customers, 42 bookings, history
  database/schema.sql       8 tables + sim_state        database/db.py   connection, clock, audit helper
  services/                 <- all business logic (no Streamlit imports)
    fleet_monitor.py        status sync + SAFETY GUARD (agent can restrict, never release)
    incident_engine.py      8 detectors -> classified incidents
    risk_engine.py          transparent 0-100 risk score (rules documented in the file)
    booking_engine.py       create/edit/cancel + the single no-double-booking check
    reassignment_engine.py  hard checks, policy checks, ranking, apply-after-revalidation
    notification_service.py in-app simulator (optional SMTP, honest status)
    escalation_service.py   manager workflow (approve/reject/resolve/return-to-service/close)
    agent.py                Observe -> Analyze -> Decide -> Act -> Verify
    simulation.py           clock, telemetry, 5 scenarios, anti-duplicate guard
    reporting.py            KPIs, chart data, CSV exports
    summarizer.py           template summaries (+ optional LLM wording polish)
  views/                    the 8 dashboard pages (+ ui.py helpers)
  tests/                    48 pytest tests (incidents, bookings, reassignment, safety)
```

(The pages folder is called `views/` so Streamlit does not auto-create a second, unstyled navigation.)

---

## 3. Architecture and agent workflow

```mermaid
flowchart LR
    subgraph Observe
      A[Bookings + simulated telemetry in SQLite] --> B[sync_statuses]
    end
    subgraph Analyze
      B --> C[Incident engine<br/>8 detectors]
      C --> D[Risk engine<br/>score 0-100 + severity]
    end
    subgraph Decide
      D --> E{Deterministic rules<br/>R-OVD / R-LOW / R-SVC / R-SAF / R-IMM / R-DMG / R-RSK}
    end
    subgraph Act
      E -->|authorised and safe| F[Restrict vehicle<br/>Reassign booking<br/>Notify customer simulated]
      E -->|needs a human| G[Create manager escalation]
    end
    subgraph Verify
      F --> H[Re-read DB: status changed?<br/>no overlap? notification exists?]
      G --> H
      H --> I[(agent_actions + audit_logs)]
      H --> J[Re-detect: auto-resolve cleared incidents]
    end
    G --> M[Manager Approval Center<br/>human decision]
    M -->|approve / reject / resolve| A
```

**Design principles**

1. **Deterministic safety.** Every safety decision is plain Python rules. An LLM (optional) can only reword the
   text of a summary - it never scores, decides, or authorises.
2. **One place for each rule.** Availability lives in `booking_engine.find_conflicts`; the "never release a
   restricted vehicle" guard lives in `fleet_monitor.set_vehicle_status`.
3. **Re-validate before writing.** `apply_reassignment` re-checks everything against the *current* database state;
   a stale proposal or a manager approval cannot bypass a hard safety check.
4. **Idempotent agent.** Incidents have a `dedupe_key`; running the agent 10 times creates one incident,
   one escalation, one notification per situation.
5. **Everything persists** in SQLite and is audit-logged.

### What the agent may and may not do

| The agent MAY (automatically) | The agent may NEVER |
|---|---|
| Create/update incidents and risk scores | Resolve a damage dispute |
| Lock out (restrict) an unsafe / overdue-service / damaged vehicle | Lift an immobilisation |
| Reassign a booking to a replacement that passes **all** hard and policy checks | Return an unsafe / maintenance vehicle to service |
| Create simulated customer notifications | Approve a policy exception (category/price/distance change) |
| Create manager escalations | Reassign to an unsafe, immobilised or maintenance vehicle |

### Risk score (0-100)

`score = severity (10/25/40/55) + safety flag (+20) + unresolved damage (+10) + overdue (3/hour, max 15)
+ booking impact (6 per affected booking, max 15, +5 if a pickup is within 3h)`, capped at 100.
Score bands: **>=70 Critical, >=50 High, >=30 Medium, else Low**; the rule's base severity is never lowered.

### Replacement ranking

Hard checks (never overridable): not unsafe/immobilised/maintenance, inspection not failed, no unresolved major/disputed
damage, service not overdue, enough fuel/battery, free for the **whole** booking period incl. 30 min turnaround.
Policy checks (agent must ask a manager): different category, or home branch > 15 km from the pickup branch.
Rank = category match (50/20) + distance (30 - 1.5 x km) + availability slack (<=10) + charge margin (<=10).

---

## 4. Dashboard pages

1. **Operations Overview** - KPIs, status donut, top open incidents, recent agent actions.
2. **Live Fleet Monitor** - colour-coded table, search/filters, **Simulate Telemetry Update**, offline branch map (labelled simulated), simulated refuel.
3. **Booking Management** - view, create, edit, cancel with conflict validation; at-risk bookings with ranked replacements and rejection reasons.
4. **AI Agent Center** - Run Agent Now, Advance 15 min / 1 h, five scenarios, Reset; run metrics, decision history with *why this action*, risk rules.
5. **Incident Management** - filter by severity/type/vehicle/status, details, summaries, resolution notes.
6. **Manager Approval Center** - pending queue, damage disputes, immobilisation/safety, approve/reject, return-to-service checklist, audit trail.
7. **Customer Notifications** - history, message preview, honest delivery status.
8. **Reports & Analytics** - overdue trend, utilization, incident distribution, reassignment success rate, mean resolution time, 7 CSV downloads.

### Optional integrations (OFF by default; configured only by environment variables)

- LLM summary wording: `pip install anthropic`, set `ANTHROPIC_API_KEY`. Falls back silently to templates.
- Real e-mail: `FLEETGUARD_REAL_DELIVERY=1` plus `FLEETGUARD_SMTP_HOST/PORT/USER/PASSWORD/FROM`. A message is marked *Sent* only if SMTP succeeded.

---

## 5. Hackathon presentation

### Overview (30 seconds)
Rental fleets lose money and trust when a car comes back late, fails an inspection or runs out of fuel and the next
customer is left waiting. FleetGuard AI is an agent that notices, decides what is safe to fix automatically,
fixes it, tells the customer, and hands everything risky to a human with the evidence attached.

### Key innovation and impact
- **Safe autonomy**: automation is bounded by hard-coded rules; humans own every irreversible or liability decision.
- **Transparent**: every action shows its rule ID, reasoning, verification result and audit entry.
- **Self-checking**: each action is verified by re-reading the database; the run re-detects to confirm incidents cleared.
- **Impact**: fewer stranded customers, no double-bookings, faster response (minutes vs. a manual morning review), full audit trail.

### Two-minute demo script

| Time | Do this | Say / point at |
|---|---|---|
| 0:00 | Open **Operations Overview** | "24 simulated vehicles, 25 live bookings. The agent has not run yet." |
| 0:15 | **AI Agent Center -> Run Agent Now** | "Observe, Analyze, Decide, Act, Verify. It found 12 situations, reassigned 3 bookings automatically, and sent 4 to a manager." |
| 0:35 | Open **Decision history** -> pick a REASSIGN action | "Rule R-RSK-1: replacement passed every check; see the verification note." |
| 0:50 | Click **Simulate Overdue Return** | "A renter misses the return time. Incident, risk score, customer notified, next booking protected." Then click it again: "refused - no duplicates." |
| 1:10 | Click **Simulate Damage Dispute**, open **Manager Approval Center** | "The agent held the vehicle but will not decide liability. Evidence, recommendation, assigned manager." Resolve it with a comment. |
| 1:30 | **Simulate Vehicle Immobilisation**; try **Return to service** without ticking the inspection | "Blocked. Only a manager with a confirmed inspection can release it." |
| 1:45 | **Customer Notifications** and **Reports & Analytics** | "Messages are logged, never claimed as delivered. Reassignment success rate, resolution time, CSV export." |
| 2:00 | Run `pytest` (optional, 3 s) | "48 tests cover the safety rules." |

Tip: press **Reset Demo Data** between rehearsals.

### Likely judge questions and honest answers

- **Is this a real AI agent or just rules?** The decision loop is an agent (observe, decide, act, verify, audit) driven by deterministic rules by design - for safety-critical operations predictability and auditability matter more than a free-form model. An LLM can optionally improve summary wording, but never makes decisions.
- **Why not let an LLM decide?** An LLM could hallucinate that an unsafe car is fine. Our guarantees (never rent unsafe vehicles, never double-book) are code-enforced and unit-tested.
- **Is the data real?** No. Vehicles, customers and telemetry are simulated and labelled as such. The service layer is independent of Streamlit, so a real telematics feed could replace `simulation.py`.
- **How do you avoid duplicate incidents?** Each situation has a dedupe key; repeated runs update the existing incident. Scenario buttons refuse to re-inject an unresolved problem. Tested.
- **What if the agent is wrong?** Reassignment is re-validated before writing, verified after, and audit-logged. Managers can reject. Risky cases never auto-execute.
- **How would it scale?** Move SQLite to PostgreSQL, run the agent on a scheduler or event stream, replace the simulator with telematics webhooks.
- **How are notifications handled?** Logged in-app only; real delivery needs explicit configuration and is marked *Sent* only if the send succeeded.

### Limitations of the simulation
Simulated telemetry and fuel model (simple linear drift); a 12-hour assumed extension for overdue rentals; branch distances are straight-line (haversine), not road distances; no pricing engine, payments, authentication or multi-user concurrency; an incident a manager closes manually while the condition persists is not re-opened automatically; single-process SQLite.

### Future enhancements
Real telematics integration, road-distance routing, ML overdue/no-show prediction (scikit-learn) feeding the risk score, role-based login, e-mail/SMS provider integration, dynamic pricing for category upgrades, a mobile manager app with push alerts.

---

## 6. Demo scenarios judges can trigger

| Button | What happens |
|---|---|
| Run Agent Now | Seeded issues: overdue V-005, unsafe V-012, low fuel V-004/V-016, low battery V-020, service-overdue V-014 -> auto reassignments, a policy-exception proposal, a safety escalation |
| Simulate Overdue Return | A rental becomes 95 min overdue; its next booking gets a delay notice or a replacement |
| Simulate Low Battery / Fuel | A vehicle with a pickup soon drops to 6%; booking moved, refuel recommended |
| Simulate Service Due | Vehicle service becomes overdue; vehicle withheld, bookings moved |
| Simulate Damage Dispute | Disputed damage on return; vehicle held; manager escalation (never auto-resolved) |
| Simulate Vehicle Immobilisation | Vehicle immobilised; critical escalation (never auto-released) |
| Advance 15 min / 1 hour | Clock moves, rentals return or start, fuel burns, agent runs |
| Reset Demo Data | Fresh simulated dataset |
