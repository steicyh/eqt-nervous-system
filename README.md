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

## The final prototype experience

The visual prototype is organised in minimalist chapters — **Home, Today vs
tomorrow, Agents, Orchestrator, Every morning, Proof & numbers, Close** — so
the story is read one idea at a time rather than as an endless scroll. Home
opens with **María, an illustrative customer** (not a real person): today she
discovers a limitation, contacts support, waits and escalates; with EQT the
system acts earlier so she never has to chase us. A **30-second story** then
shows one signal travelling: critical merchant → deal audit → 111
highest-combined-risk deals → Order Impact → human approval → sanity check.

A decision-speed clock frames the value as time, not features: today the
problem may wait **14 days** before someone looks at it; the production
target is the next morning at **07:10**, in the approver's email, with the
proposed action ready. That clock is an illustrative operating target, not a
measured result from the sample.

### Prevention at origin

The cheapest defect is the one that never gets published. The proposal moves
the first gate to deal creation:

1. **Mandatory merchant checklist** — Is this Final Sale? Why? Can the date
   change? What happens if the merchant cancels?
2. **Automatic validation** — category, deal copy, sale policy, similar deals
   and defect risk are cross-checked before publication.
3. **Risk-based friction** — normal deals publish fast, contradictions block
   publication, and high-risk Final Sale deals need human review first.

In the supplied sample, `is_final_sale_misconfigured` is provided as a signal
and the prototype turns it into prioritised action. In production, the
publication gate would infer that risk before the first sale.

### Agents, in human words

- **Deal Quality Gate** — “I stop the error from being published.”
- **Merchant Enforcement** — “I spot merchants that are falling.”
- **Order Impact** — “I protect orders already affected.”
- **Prevention Engine** — “I stop the same error coming back.”
- **Orchestrator** — “I make the agents call each other and keep the trace.”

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

### Failure and self-healing (production design)

The visual prototype includes a “break the system” simulation: the orders
source arrives late, the sanity check holds the digest, the run retries over
the same queue and recovers with the 111 deals intact, 0 lost and 0
duplicates, and the digest arrives at 07:10 declaring the incident. In this
codebase, transient failures are retried and a final failure writes a failure
digest and `error.json` instead of reporting false success. Full idempotent
recovery across live systems is production design, not claimed as already
built.

**Prototype vs production:** this prototype already generates `digest.md`,
traces the causal chain and deduplicates open alerts across runs (542
suppressed on the second run). Scheduling the morning run, sending the email
and connecting to live deal, merchant, order and refund systems are the
production step, not part of this codebase.

## The ask: 30-day audit-only pilot

Day 0: approve the pilot. Day 1 at 07:10: the first digest arrives. Day 30:
kill gate. For 30 days the system only audits, proposes and records; nothing
affects a merchant without human approval. In 30 days we will know whether
the signal is good. If it is not, we switch it off.

## Guardrail and limitations

**The system proposes; a person decides.** No costly, merchant-facing,
customer-facing or guardrail-changing action is executed automatically.

Limitations are explicit: detection is deterministic/rules-based rather than
LLM-driven, event transport is an in-process queue rather than production
infrastructure, thresholds need calibration on the full company universe, and
observed refund exposure is not proof of incremental refunds caused by a
defect. Sample figures describe the supplied dataset, not company totals.
