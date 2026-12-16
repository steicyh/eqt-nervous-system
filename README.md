# EQT Nervous System — prototype

Working prototype for the Customer Experience Project Manager – AI Builder
case study (fictional marketplace "MegaDeals", Elevate Quality & Trust
initiative). Three detector agents feed one orchestrator; every action that
costs money or changes a merchant's status requires human approval.

## What it does

1. **Deal Quality Gate** — finds misconfigured Final Sale deals (and other
   high defect-probability deals), ranks them by refund exposure in the
   sample plus defect risk, and proposes correcting the sale policy or
   pausing the deal.
2. **Merchant Enforcement** — finds critical-trajectory merchants that are
   still active and proposes graduated consequences: warning with a quality
   plan → probation with a 14-day improvement plan → pause deals and run a
   proactive refund review.
3. **Prevention Engine** — ranks repeat, preventable escalation root causes
   and measures false chatbot deflections by intent, so upstream fixes get
   an owner instead of another case queue.

The **orchestrator chains** the agents: a critical-but-active merchant
automatically triggers an audit of its deals. Deals at the intersection
(critical merchant **and** misconfigured deal) are escalated first — they are
the first action queue. Every step is written to an auditable trace.

## Results on the provided sample (110,000 rows, 6 CSVs)

Figures describe the sample, not the company.

- **3,045 misconfigured deals** — 79.8% of Final Sale deals — carrying
  **$587,528** of sample refunds.
- **63 of 157 critical-trajectory merchants are still active**, with
  **504 active deals**.
- Top 5 root causes = **76.6%** of escalations; **83.3%** were preventable.
- Chatbot deflects **68.0%** of sessions, but **24.6%** of those deflections
  are false.
- **111 deals** sit at the intersection (critical merchant + misconfigured
  deal) and form the first action queue.

## Run it

Requirements: Python 3.10+ and pandas. No API keys needed.

```bash
pip install -r requirements.txt
python3 orchestrator.py --data /path/to/dataset --out output
```

The dataset folder must contain the 6 CSVs: `deals.csv`, `merchants.csv`,
`orders.csv`, `cs_contacts.csv`, `escalations.csv`, `chatbot_sessions.csv`.

> **Confidentiality:** the case dataset is confidential and is **not**
> included in this repository. `data/` and `output/` are git-ignored so the
> CSVs and any ID-level outputs can never be committed by accident. Place
> the dataset in a local `data/` folder (or any path outside the repo) and
> point `--data` at it.

### Try it without the confidential dataset

A tiny synthetic dataset generator is included so anyone can smoke-test the
pipeline end to end:

```bash
python3 make_sample_data.py --out sample_data
python3 orchestrator.py --data sample_data --out sample_output
```

The synthetic data is illustrative only; its figures will not match the
case results above.

## Outputs (`output/`)

- `report.md` — headline findings from the run
- `action_queue_deals.csv` — misconfigured deals ranked by refund exposure + defect risk
- `action_queue_merchants.csv` — critical-but-active merchants with graduated consequences
- `action_queue_chained_escalations.csv` — the intersection queue, escalated first
- `prevention_root_causes.csv` — repeat preventable root causes, ranked
- `prevention_chatbot_intents.csv` — false-deflection rate by intent
- `summary.json` / `audit_trace.json` — machine-readable summary and full agent chain

## AI maturity level, honestly

Agents detect, rank and chain findings (a critical merchant triggers an
audit of its deals), and propose actions with an auditable trace. A human
approves anything that pauses a merchant, changes a policy or refunds a
customer (`human_approval_required = true` on every such row). That is
deliberate: autonomy where it is safe, approval where it costs. The
prototype is deterministic by design — no LLM calls — so every number is
reproducible from the data; an LLM layer for drafting explanations or
merchant communications would sit on top of, not instead of, these
detectors.

## Repository contents

- `orchestrator.py` — the three agents + orchestrator (single file, pandas only)
- `make_sample_data.py` — synthetic smoke-test data generator
- `requirements.txt`
- `.gitignore` — excludes `data/`, `output/`, sample folders and CSVs
