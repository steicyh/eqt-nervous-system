# EQT Nervous System — L9 in miniature

**One signal travels through the operation before the customer has to chase
us.** A critical merchant triggers a deal audit; the affected deals trigger
Order Impact; repeat root causes trigger re-audits. The system proposes
prioritised action queues, checks its own chain, suppresses duplicate alerts
and stops for human approval before anything costly or customer-facing
happens.

This is a working prototype for the Customer Experience PM – AI Builder case.
It ingests the six supplied CSVs — deals, merchants, orders, CS contacts,
escalations and chatbot sessions — with no API keys required.

## The 20-second proof

On the supplied sample, the causal chain produces:

> **63 of 157 critical merchants still active** → scoped deal audits →
> **111 highest-combined-risk deals** → **1,092 orders reviewed** →
> **354 orders queued for human resolution/refund review** → causal trace,
> stakeholder digest and duplicate-alert suppression.

The wider scan also finds **3,045 misconfigured Final Sale deals (79.8%)**
with **$587,528 of observed refund exposure** — exposure on those deals, not
proof that every refund was caused by the misconfiguration — and 504 live
deals belonging to the critical-but-active merchants.

```mermaid
flowchart LR
    M["Merchant Enforcement<br/>63/157 critical merchants still active"]
    D["Deal Quality Gate<br/>scoped audit per merchant event"]
    C["111 chained deals<br/>highest combined risk"]
    O["Order Impact<br/>1,092 orders · 354 to review"]
    H["Human approval<br/>system proposes, person decides"]
    S["Self-checks<br/>schema validation · causal trace<br/>digest · alert deduplication"]
    P["Prevention Engine<br/>repeat root cause crosses threshold"]
    R["Linked re-audit<br/>prevention brief + upstream fix"]

    M -->|"critical_merchant_detected"| D
    D --> C
    C -->|"affected_deals_detected"| O
    O --> H
    H --> S
    P -->|"repeat_root_cause_threshold"| R
    R --> H
```

## Why L9 — and why not L10

The **prototype reaches L9 in miniature** under the brief's definition:
agents trigger other agents based on findings, detect risk proactively and
make unprompted proposals. Those invocations are observable in
`audit_trace.json`, not just described in this README.

It is **not L10**. It does not run operational cycles autonomously or execute
consequences. A human approves anything that pauses a merchant, changes a
deal policy, reviews a refund, contacts a customer, implements an upstream
fix or changes a chatbot guardrail. Informational prevention briefs are the
only exception; the fixes they propose still require approval.

## Run it

```bash
pip install -r requirements.txt
python3 orchestrator.py --data /path/to/dataset --out output
```

The dataset folder must contain the 6 CSVs (`deals`, `merchants`, `orders`,
`cs_contacts`, `escalations`, `chatbot_sessions`). No API keys are needed.
Run it twice against the same `--out` folder to see alert deduplication: the
second run suppresses alerts that are already open in `output/state.json`.

Run the lightweight automated tests with:

```bash
python3 -m unittest discover -s tests -v
```

## How the agents call each other

1. **Merchant Enforcement** detects critical-trajectory merchants that are
   still active and publishes one `critical_merchant_detected` event per
   merchant.
2. The orchestrator dispatches each event to **Deal Quality Gate**, which runs
   a scoped audit of that merchant's deals. Deals that are both
   merchant-critical and misconfigured become the first escalation queue.
3. That affected-deal finding publishes `affected_deals_detected`, invoking
   **Order Impact**. Order Impact joins `orders` with `cs_contacts` and queues
   denied refunds, unresolved/escalated/reopened contacts and stranded
   unredeemed orders for human resolution or proactive-refund review.
4. **Prevention Engine** publishes `repeat_root_cause_threshold` when a root
   cause is at least 5% of escalations and at least 50% repeat and 50%
   preventable. Each event invokes a linked deal/merchant re-audit and creates
   a prevention brief with owner and due date.
5. **Sanity checks before action.** Required source columns are validated,
   every dispatch is causally traced, queues carry explicit
   `human_approval_required` flags, and the digest separates evidence,
   decisions waiting and known limits.
6. **Alert memory** stores hashed alert keys, first/last seen timestamps and
   open status in `state.json`; repeat runs do not duplicate open alerts. On
   the supplied sample, a second run suppressed all 542 already-open alerts.
7. Transient source/agent failures are retried. A final failure writes a
   failure `digest.md` and `error.json` and exits non-zero; it never reports
   a false success.

`audit_trace.json` records the causal chain for every dispatch:
`triggered_by`, source agent, destination agent, summarized evidence and
result. Raw entity IDs stay in the local action queues, not in the aggregate
report, digest, trace evidence or alert state.

## Outputs (`output/`)

- `digest.md` — stakeholder digest: decisions waiting, evidence, alert memory
- `report.md` — fuller run report and orchestration explanation
- `action_queue_deals.csv` — misconfigured deals ranked by observed refund
  exposure + defect risk
- `action_queue_merchants.csv` — critical-but-active merchants with graduated
  proposed consequences
- `action_queue_chained_escalations.csv` — deals escalated by merchant events
- `action_queue_order_impact.csv` — orders/customers queued by Order Impact
- `prevention_root_causes.csv` — repeat preventable root causes, ranked
- `prevention_reaudit_queue.csv` — re-audits and briefs triggered by Prevention
- `prevention_chatbot_intents.csv` — false-deflection rate by intent
- `summary.json` — machine-readable aggregate summary
- `audit_trace.json` — causal event/agent trace
- `state.json` — persistent hashed alert memory for deduplication
- `error.json` — written only when a run fails, alongside a failure digest

## Daily operating routine (production proposal)

In production, nobody should have to remember to run this. The system runs
automatically every morning over new deals, merchants, orders and contacts,
and emails one daily digest to the approvers and reviewers who own the
queues. The digest is a decision inbox, not a long report:

- **What changed since yesterday** — new high-risk deals, merchants that
  deteriorated, newly affected orders.
- **What the system proposes** and the expected impact of approving it.
- **What is still pending**, how long it has been waiting and who owns it,
  so nothing is silently forgotten.
- **Direct links to each queue**, with the causal trace showing which agent
  called which.
- **Sanity-check traffic light** — figures reconciled, guardrails active,
  known limits stated.

Every approval, rejection and silence is recorded with date and owner. A
critical action with no decision after 48 hours escalates to the next owner
in the following digest. The email carries aggregates and queue links only —
no sensitive customer data.

**Prototype vs production:** this prototype already generates `digest.md`,
traces the causal chain and deduplicates open alerts across runs (542
suppressed on the second run). Scheduling the morning run, sending the email
and connecting to live deal, merchant, order and refund systems are the
production step, not part of this codebase.

## Guardrail and limitations

**The system proposes; a person decides.** No costly, merchant-facing,
customer-facing or guardrail-changing action is executed automatically.

Limitations are explicit: detection is deterministic/rules-based rather than
LLM-driven, event transport is an in-process queue rather than production
infrastructure, thresholds need calibration on the full company universe, and
observed refund exposure is not proof of incremental refunds caused by a
defect. Sample figures describe the supplied dataset, not company totals.
