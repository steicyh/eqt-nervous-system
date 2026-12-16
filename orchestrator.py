#!/usr/bin/env python3
"""
EQT Nervous System - prototype orchestrator.

Three detector agents feed one orchestrator:
  1. Deal Quality Gate      -> misconfigured Final Sale / high defect-probability deals
  2. Merchant Enforcement   -> critical-trajectory merchants still active
  3. Prevention Engine      -> repeat preventable root causes + false chatbot deflections

The orchestrator chains findings (a critical merchant triggers an audit of its
deals and affected orders) and emits a prioritised action queue. Every action
that costs money or changes a merchant's status is flagged as requiring human
approval: the system proposes, a person disposes.

Usage:
    python3 orchestrator.py --data /path/to/dataset --out output
No API keys required. Pure pandas.
"""
import argparse
import json
from pathlib import Path

import pandas as pd


def load(data: Path) -> dict:
    names = ["deals", "merchants", "orders", "cs_contacts", "escalations", "chatbot_sessions"]
    frames = {}
    for name in names:
        path = data / f"{name}.csv"
        if not path.exists():
            raise SystemExit(f"Missing required file: {path}")
        frames[name] = pd.read_csv(path)
    return frames


def truthy(series: pd.Series) -> pd.Series:
    return series.astype(str).str.lower().isin(["true", "1", "yes"])


# --- Agent 1: Deal Quality Gate -------------------------------------------
def deal_quality_gate(deals: pd.DataFrame, orders: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    bad = deals[truthy(deals["is_final_sale_misconfigured"])].copy()
    risky = deals[(deals["defect_probability_score"] >= 0.5) & (~truthy(deals["is_final_sale_misconfigured"]))].copy()

    refund_by_deal = (
        orders.groupby("deal_id")["refund_amount_usd"].sum().rename("refund_usd_sample")
    )
    bad = bad.join(refund_by_deal, on="deal_id").fillna({"refund_usd_sample": 0})
    bad["priority_score"] = (
        bad["refund_usd_sample"].rank(pct=True) * 0.6
        + bad["defect_probability_score"] * 0.4
    )
    queue = bad.sort_values("priority_score", ascending=False)[
        ["deal_id", "merchant_id", "category", "country", "sale_policy",
         "defect_probability_score", "units_sold_30d", "refund_usd_sample", "priority_score"]
    ].copy()
    queue["proposed_action"] = "correct_sale_policy_or_pause_deal"
    queue["human_approval_required"] = True

    final_sale = deals[deals["sale_policy"].astype(str).str.lower().str.contains("final")]
    stats = {
        "misconfigured_deals": int(len(bad)),
        "misconfigured_share_of_final_sale": round(len(bad) / max(len(final_sale), 1), 4),
        "high_defect_risk_deals": int(len(risky)),
        "refund_usd_on_misconfigured": round(float(bad["refund_usd_sample"].sum()), 2),
    }
    return queue, stats


# --- Agent 2: Merchant Enforcement ----------------------------------------
def merchant_enforcement(merchants: pd.DataFrame, orders: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    critical = merchants[merchants["quality_trajectory"].astype(str).str.lower() == "critical"].copy()
    still_active = critical[critical["status"].astype(str).str.lower() == "active"].copy()

    refund_by_merchant = orders.groupby("merchant_id")["refund_amount_usd"].sum().rename("refund_usd_sample")
    still_active = still_active.join(refund_by_merchant, on="merchant_id").fillna({"refund_usd_sample": 0})
    still_active["priority_score"] = (
        still_active["contact_rate_per_order"].rank(pct=True) * 0.35
        + still_active["refund_rate_per_order"].rank(pct=True) * 0.35
        + (still_active["avg_response_days"] / still_active["avg_response_days"].max()) * 0.30
    )

    def consequence(row):
        if row["priority_score"] >= 0.85:
            return "pause_deals_and_proactive_refund_review"
        if row["priority_score"] >= 0.65:
            return "probation_with_14_day_improvement_plan"
        return "warning_with_quality_plan"

    queue = still_active.sort_values("priority_score", ascending=False)[
        ["merchant_id", "category", "country", "active_deals", "avg_rating",
         "contact_rate_per_order", "refund_rate_per_order", "avg_response_days",
         "refund_usd_sample", "priority_score"]
    ].copy()
    queue["proposed_action"] = [consequence(r) for _, r in still_active.sort_values(
        "priority_score", ascending=False).iterrows()]
    queue["human_approval_required"] = True

    stats = {
        "critical_merchants": int(len(critical)),
        "critical_still_active": int(len(still_active)),
        "active_deals_of_critical_active": int(still_active["active_deals"].sum()),
    }
    return queue, stats


# --- Agent 3: Prevention Engine -------------------------------------------
def prevention_engine(escalations: pd.DataFrame, chatbot: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    causes = (
        escalations.groupby("root_cause")
        .agg(escalations=("escalation_id", "count"),
             repeat_share=("is_repeat_root_cause", lambda s: truthy(s).mean()),
             preventable_share=("was_preventable", lambda s: truthy(s).mean()),
             avg_resolution_days=("resolution_days", "mean"))
        .sort_values("escalations", ascending=False)
        .reset_index()
    )
    causes["share_of_escalations"] = causes["escalations"] / causes["escalations"].sum()
    causes["proposed_action"] = "assign_prevention_owner_and_fix_upstream"
    causes["human_approval_required"] = False

    deflected = chatbot[truthy(chatbot["was_deflected"])]
    false_defl = deflected[truthy(deflected["is_false_deflection"])]
    by_intent = (
        chatbot.groupby("intent_detected")
        .apply(lambda g: pd.Series({
            "sessions": len(g),
            "deflected": int(truthy(g["was_deflected"]).sum()),
            "false_deflections": int(truthy(g["is_false_deflection"]).sum()),
        }))
        .reset_index()
    )
    by_intent["false_deflection_rate_of_deflected"] = (
        by_intent["false_deflections"] / by_intent["deflected"].replace(0, pd.NA)
    )
    by_intent = by_intent.sort_values("false_deflection_rate_of_deflected", ascending=False)
    by_intent["proposed_action"] = "tighten_deflection_guardrail_for_intent"
    by_intent["human_approval_required"] = False

    stats = {
        "top5_root_cause_share": round(float(causes.head(5)["share_of_escalations"].sum()), 4),
        "preventable_share": round(float(truthy(escalations["was_preventable"]).mean()), 4),
        "chatbot_deflection_rate": round(len(deflected) / max(len(chatbot), 1), 4),
        "false_deflection_share_of_deflected": round(len(false_defl) / max(len(deflected), 1), 4),
    }
    return causes, by_intent, stats


# --- Orchestrator ----------------------------------------------------------
def orchestrate(frames: dict, out: Path) -> dict:
    trace = []
    deal_queue, deal_stats = deal_quality_gate(frames["deals"], frames["orders"])
    trace.append({"agent": "deal_quality_gate", "findings": deal_stats})

    merchant_queue, merchant_stats = merchant_enforcement(frames["merchants"], frames["orders"])
    trace.append({"agent": "merchant_enforcement", "findings": merchant_stats})

    # Chaining: a critical-but-active merchant triggers an audit of its deals.
    critical_ids = set(merchant_queue["merchant_id"])
    chained = deal_queue[deal_queue["merchant_id"].isin(critical_ids)].copy()
    chained["proposed_action"] = "escalate:merchant_critical_and_deal_misconfigured"
    trace.append({
        "agent": "orchestrator",
        "chain": "critical merchant -> deal audit",
        "deals_escalated_by_chain": int(len(chained)),
        "merchants_in_chain": int(chained["merchant_id"].nunique()),
    })

    causes, intents, prev_stats = prevention_engine(frames["escalations"], frames["chatbot_sessions"])
    trace.append({"agent": "prevention_engine", "findings": prev_stats})

    out.mkdir(parents=True, exist_ok=True)
    deal_queue.to_csv(out / "action_queue_deals.csv", index=False)
    merchant_queue.to_csv(out / "action_queue_merchants.csv", index=False)
    chained.to_csv(out / "action_queue_chained_escalations.csv", index=False)
    causes.to_csv(out / "prevention_root_causes.csv", index=False)
    intents.to_csv(out / "prevention_chatbot_intents.csv", index=False)

    summary = {**deal_stats, **merchant_stats, **prev_stats,
               "chained_deals_escalated": int(len(chained))}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    (out / "audit_trace.json").write_text(json.dumps(trace, indent=2))

    report = f"""# EQT Nervous System - prototype run

Sample data only (6 CSVs, {sum(len(f) for f in frames.values()):,} rows). Figures describe the sample, not the company.

## What the agents found
- **Deal Quality Gate:** {deal_stats['misconfigured_deals']:,} misconfigured Final Sale deals
  ({deal_stats['misconfigured_share_of_final_sale']:.1%} of Final Sale), carrying
  ${deal_stats['refund_usd_on_misconfigured']:,.0f} of sample refunds.
- **Merchant Enforcement:** {merchant_stats['critical_still_active']} of {merchant_stats['critical_merchants']}
  critical-trajectory merchants are still active, with {merchant_stats['active_deals_of_critical_active']:,} active deals.
- **Prevention Engine:** top 5 root causes = {prev_stats['top5_root_cause_share']:.1%} of escalations;
  {prev_stats['preventable_share']:.1%} were preventable. Chatbot deflects
  {prev_stats['chatbot_deflection_rate']:.1%} of sessions, but
  {prev_stats['false_deflection_share_of_deflected']:.1%} of deflections are false.

## Orchestration
A critical merchant automatically triggers an audit of its deals:
**{len(chained):,} deals** sit at the intersection (critical merchant + misconfigured deal)
and are escalated first. See `action_queue_chained_escalations.csv`.

## Guardrail
Every action that pauses a merchant, changes a deal's policy or refunds a
customer is emitted with `human_approval_required = true`. The system ranks
and proposes; a person approves. Full chain in `audit_trace.json`.
"""
    (out / "report.md").write_text(report)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, help="Folder containing the 6 CSVs")
    parser.add_argument("--out", default="output", help="Output folder")
    args = parser.parse_args()
    summary = orchestrate(load(Path(args.data)), Path(args.out))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
