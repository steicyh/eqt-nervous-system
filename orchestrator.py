#!/usr/bin/env python3
"""
EQT Nervous System - L9-in-miniature prototype orchestrator.

Agents do not merely run in a fixed sequence. Findings are published as
events and the orchestrator dispatches those events to other agents:

  Merchant Enforcement --critical_merchant_detected--> Deal Quality Gate
  Deal Quality Gate    --affected_deals_detected-----> Order Impact
  Prevention Engine    --repeat_root_cause_threshold-> Deal Quality re-audit

Every dispatch is recorded in a causal audit trace. Persistent state
deduplicates open alerts across runs. Actions that cost money, affect a
merchant/customer, change a policy or change an operational guardrail require
human approval: the system proposes, a person disposes.

Usage:
    python3 orchestrator.py --data /path/to/dataset --out output
No API keys required. Pure pandas.
"""
import argparse
import hashlib
import json
import sys
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

REQUIRED_COLUMNS = {
    "deals": {"deal_id", "merchant_id", "category", "country", "sale_policy",
              "is_final_sale_misconfigured", "defect_probability_score", "units_sold_30d"},
    "merchants": {"merchant_id", "category", "country", "status", "active_deals",
                  "avg_rating", "quality_trajectory", "contact_rate_per_order",
                  "refund_rate_per_order", "avg_response_days"},
    "orders": {"order_id", "deal_id", "merchant_id", "category", "country",
               "order_amount_usd", "is_refunded", "refund_type",
               "refund_amount_usd", "is_redeemed"},
    "cs_contacts": {"contact_id", "order_id", "deal_id", "merchant_id",
                    "resolution_outcome", "internal_transfers", "was_reopened"},
    "escalations": {"escalation_id", "order_id", "merchant_id", "category",
                    "root_cause", "is_repeat_root_cause", "was_preventable",
                    "resolution_days"},
    "chatbot_sessions": {"intent_detected", "was_deflected", "is_false_deflection"},
}

PREVENTION_SHARE_THRESHOLD = 0.05
PREVENTION_REPEAT_THRESHOLD = 0.50
PREVENTION_PREVENTABLE_THRESHOLD = 0.50


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def subject_ref(value) -> str:
    """Stable non-identifying reference for traces/state (never the raw ID)."""
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]


def truthy(series: pd.Series) -> pd.Series:
    return series.astype(str).str.lower().isin(["true", "1", "yes"])


def run_with_retry(label, fn, trace, attempts=3, backoff_seconds=0.05):
    """Retry transient agent/source failures; never disguise a final failure."""
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except (OSError, IOError, TimeoutError) as exc:  # transient class
            last_error = exc
            trace.append({
                "event_type": "agent_retry",
                "triggered_by": "transient_failure",
                "source_agent": label,
                "destination_agent": label,
                "evidence": {"attempt": attempt, "error_type": type(exc).__name__},
                "result": "retrying" if attempt < attempts else "failed",
                "status": "retry" if attempt < attempts else "failed",
            })
            if attempt < attempts:
                time.sleep(backoff_seconds * attempt)
    raise last_error


def load(data: Path, trace=None) -> dict:
    trace = trace if trace is not None else []
    frames = {}
    for name, required in REQUIRED_COLUMNS.items():
        path = data / f"{name}.csv"
        if not path.exists():
            raise FileNotFoundError(f"Missing required source file: {path}")
        frame = run_with_retry(f"source:{name}", lambda p=path: pd.read_csv(p), trace)
        missing = required - set(frame.columns)
        if missing:
            raise ValueError(f"{name}.csv is missing required columns: {sorted(missing)}")
        frames[name] = frame
    return frames


class EventBus:
    """In-process event queue. Handlers are other agents, invoked by findings."""

    def __init__(self, trace):
        self.trace = trace
        self.queue = deque()
        self.handlers = {}
        self.sequence = 0

    def subscribe(self, event_type, destination_agent, handler):
        self.handlers[event_type] = (destination_agent, handler)

    def publish(self, event_type, source_agent, payload, evidence, triggered_by="scheduled_scan"):
        event = {
            "event_id": uuid.uuid4().hex[:16],
            "event_type": event_type,
            "source_agent": source_agent,
            "payload": payload,
            "evidence": evidence,
            "triggered_by": triggered_by,
        }
        self.queue.append(event)
        return event

    def dispatch_all(self):
        results = {}
        while self.queue:
            event = self.queue.popleft()
            destination, handler = self.handlers[event["event_type"]]
            self.sequence += 1
            result = handler(event)
            results.setdefault(event["event_type"], []).append(result)
            self.trace.append({
                "sequence": self.sequence,
                "event_id": event["event_id"],
                "event_type": event["event_type"],
                "triggered_by": event["triggered_by"],
                "source_agent": event["source_agent"],
                "destination_agent": destination,
                "evidence": event["evidence"],
                "result": result.get("trace_result", {}),
                "status": "completed",
            })
        return results


# --- Agent 1: Deal Quality Gate -------------------------------------------
def _deal_queue(deals: pd.DataFrame, orders: pd.DataFrame) -> pd.DataFrame:
    bad = deals[truthy(deals["is_final_sale_misconfigured"])].copy()
    refund_by_deal = orders.groupby("deal_id")["refund_amount_usd"].sum().rename("refund_usd_sample")
    bad = bad.join(refund_by_deal, on="deal_id").fillna({"refund_usd_sample": 0})
    if len(bad):
        bad["priority_score"] = (
            bad["refund_usd_sample"].rank(pct=True) * 0.6
            + bad["defect_probability_score"] * 0.4
        )
    else:
        bad["priority_score"] = pd.Series(dtype=float)
    queue = bad.sort_values("priority_score", ascending=False)[
        ["deal_id", "merchant_id", "category", "country", "sale_policy",
         "defect_probability_score", "units_sold_30d", "refund_usd_sample", "priority_score"]
    ].copy()
    queue["proposed_action"] = "correct_sale_policy_or_pause_deal"
    queue["human_approval_required"] = True
    return queue


def deal_quality_gate(deals: pd.DataFrame, orders: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    queue = _deal_queue(deals, orders)
    risky = deals[(deals["defect_probability_score"] >= 0.5)
                  & (~truthy(deals["is_final_sale_misconfigured"]))]
    final_sale = deals[deals["sale_policy"].astype(str).str.lower().str.contains("final")]
    stats = {
        "misconfigured_deals": int(len(queue)),
        "misconfigured_share_of_final_sale": round(len(queue) / max(len(final_sale), 1), 4),
        "high_defect_risk_deals": int(len(risky)),
        # Exposure observed on those deals, not incremental/caused refunds.
        "refund_usd_on_misconfigured": round(float(queue["refund_usd_sample"].sum()), 2),
    }
    return queue, stats


def audit_deals_for_merchant(deals, orders, merchant_id) -> pd.DataFrame:
    """Scoped re-audit invoked by a critical-merchant event."""
    scoped = deals[deals["merchant_id"] == merchant_id]
    return _deal_queue(scoped, orders)


# --- Agent 2: Merchant Enforcement ----------------------------------------
def merchant_enforcement(merchants: pd.DataFrame, orders: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    critical = merchants[merchants["quality_trajectory"].astype(str).str.lower() == "critical"].copy()
    still_active = critical[critical["status"].astype(str).str.lower() == "active"].copy()
    refund_by_merchant = orders.groupby("merchant_id")["refund_amount_usd"].sum().rename("refund_usd_sample")
    still_active = still_active.join(refund_by_merchant, on="merchant_id").fillna({"refund_usd_sample": 0})
    if len(still_active):
        still_active["priority_score"] = (
            still_active["contact_rate_per_order"].rank(pct=True) * 0.35
            + still_active["refund_rate_per_order"].rank(pct=True) * 0.35
            + (still_active["avg_response_days"] / max(still_active["avg_response_days"].max(), 1)) * 0.30
        )
    else:
        still_active["priority_score"] = pd.Series(dtype=float)

    def consequence(score):
        if score >= 0.85:
            return "pause_deals_and_proactive_refund_review"
        if score >= 0.65:
            return "probation_with_14_day_improvement_plan"
        return "warning_with_quality_plan"

    queue = still_active.sort_values("priority_score", ascending=False)[
        ["merchant_id", "category", "country", "active_deals", "avg_rating",
         "contact_rate_per_order", "refund_rate_per_order", "avg_response_days",
         "refund_usd_sample", "priority_score"]
    ].copy()
    queue["proposed_action"] = [consequence(s) for s in queue["priority_score"]]
    queue["human_approval_required"] = True
    stats = {
        "critical_merchants": int(len(critical)),
        "critical_still_active": int(len(still_active)),
        "active_deals_of_critical_active": int(still_active["active_deals"].sum()),
    }
    return queue, stats


# --- Agent 3: Order Impact (invoked by affected deals) ---------------------
def order_impact(affected_deals: pd.DataFrame, orders: pd.DataFrame,
                 contacts: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    deal_ids = set(affected_deals["deal_id"])
    scoped = orders[orders["deal_id"].isin(deal_ids)].copy()
    scoped_contacts = contacts[contacts["order_id"].isin(set(scoped["order_id"]))].copy()

    if len(scoped_contacts):
        contact_agg = scoped_contacts.groupby("order_id").agg(
            contact_count=("contact_id", "count"),
            unresolved_or_escalated_contacts=(
                "resolution_outcome",
                lambda s: int(s.isin(["unresolved", "escalated"]).sum())),
            reopened_contacts=("was_reopened", lambda s: int(truthy(s).sum())),
            max_internal_transfers=("internal_transfers", "max"),
        ).reset_index()
    else:
        contact_agg = pd.DataFrame(columns=[
            "order_id", "contact_count", "unresolved_or_escalated_contacts",
            "reopened_contacts", "max_internal_transfers"])
    scoped = scoped.merge(contact_agg, on="order_id", how="left").fillna({
        "contact_count": 0, "unresolved_or_escalated_contacts": 0,
        "reopened_contacts": 0, "max_internal_transfers": 0})

    denied = scoped["refund_type"].astype(str).str.lower() == "denied"
    bad_contact = (scoped["unresolved_or_escalated_contacts"] > 0) | (scoped["reopened_contacts"] > 0)
    stranded = (~truthy(scoped["is_redeemed"])) & (~truthy(scoped["is_refunded"])) & (scoped["contact_count"] > 0)
    queue = scoped[denied | bad_contact | stranded].copy()

    def action(row):
        if str(row["refund_type"]).lower() == "denied":
            return "proactive_refund_review"
        if row["unresolved_or_escalated_contacts"] > 0 or row["reopened_contacts"] > 0:
            return "customer_resolution_review"
        return "redemption_or_refund_review"

    queue["proposed_action"] = [action(r) for _, r in queue.iterrows()]
    queue["human_approval_required"] = True
    queue["priority_score"] = (
        queue["unresolved_or_escalated_contacts"] * 0.35
        + queue["reopened_contacts"] * 0.25
        + (queue["refund_type"].astype(str).str.lower() == "denied") * 0.25
        + queue["max_internal_transfers"].clip(upper=3) / 3 * 0.15
    )
    queue = queue.sort_values(["priority_score", "order_amount_usd"], ascending=False)
    columns = ["order_id", "deal_id", "merchant_id", "category", "country",
               "order_amount_usd", "is_refunded", "refund_type", "refund_amount_usd",
               "is_redeemed", "contact_count", "unresolved_or_escalated_contacts",
               "reopened_contacts", "max_internal_transfers", "priority_score",
               "proposed_action", "human_approval_required"]
    queue = queue[columns]
    stats = {
        "affected_deals_reviewed": int(len(deal_ids)),
        "orders_on_affected_deals": int(len(scoped)),
        "contacts_on_affected_orders": int(len(scoped_contacts)),
        "orders_requiring_review": int(len(queue)),
        "order_value_requiring_review_usd": round(float(queue["order_amount_usd"].sum()), 2),
        "refund_exposure_on_review_queue_usd": round(float(queue["refund_amount_usd"].sum()), 2),
        "denied_refunds_requiring_review": int((queue["refund_type"].astype(str).str.lower() == "denied").sum()),
    }
    return queue, stats


# --- Agent 4: Prevention Engine -------------------------------------------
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
    # The informational brief needs no approval; the operational fix does.
    causes["brief_human_approval_required"] = False
    causes["human_approval_required"] = True

    deflected = chatbot[truthy(chatbot["was_deflected"])]
    false_defl = deflected[truthy(deflected["is_false_deflection"])]
    rows = []
    for intent, group in chatbot.groupby("intent_detected"):
        rows.append({
            "intent_detected": intent,
            "sessions": len(group),
            "deflected": int(truthy(group["was_deflected"]).sum()),
            "false_deflections": int(truthy(group["is_false_deflection"]).sum()),
        })
    by_intent = pd.DataFrame(rows)
    by_intent["false_deflection_rate_of_deflected"] = (
        by_intent["false_deflections"] / by_intent["deflected"].replace(0, pd.NA))
    by_intent = by_intent.sort_values("false_deflection_rate_of_deflected", ascending=False)
    by_intent["proposed_action"] = "tighten_deflection_guardrail_for_intent"
    by_intent["human_approval_required"] = True

    stats = {
        "top5_root_cause_share": round(float(causes.head(5)["share_of_escalations"].sum()), 4),
        "preventable_share": round(float(truthy(escalations["was_preventable"]).mean()), 4),
        "chatbot_deflection_rate": round(len(deflected) / max(len(chatbot), 1), 4),
        "false_deflection_share_of_deflected": round(len(false_defl) / max(len(deflected), 1), 4),
    }
    return causes, by_intent, stats


def prevention_reaudit(root_cause, frames) -> dict:
    """Re-audit deals/merchants linked to a threshold-crossing root cause."""
    escalations = frames["escalations"][frames["escalations"]["root_cause"] == root_cause]
    linked_orders = frames["orders"][frames["orders"]["order_id"].isin(set(escalations["order_id"]))]
    linked_deals = frames["deals"][frames["deals"]["deal_id"].isin(set(linked_orders["deal_id"]))]
    misconfigured = linked_deals[truthy(linked_deals["is_final_sale_misconfigured"])]
    owner_by_cause = {
        "Final Sale misconfiguration": "Content Ops",
        "Voucher expired — policy ambiguity": "Content Ops",
        "Merchant closed — no refund path": "Merchant Ops",
        "Booking system sync failure": "Product & Tech",
        "Duplicate charge — payment gateway": "Finance / Payments",
    }
    base_date = pd.to_datetime(frames["escalations"].get("escalation_date"), errors="coerce").max()
    due = (base_date + timedelta(days=14)).date().isoformat() if pd.notna(base_date) else "14_days_after_run"
    return {
        "root_cause": root_cause,
        "escalations": int(len(escalations)),
        "merchants_linked": int(escalations["merchant_id"].nunique()),
        "orders_linked": int(len(linked_orders)),
        "deals_reaudited": int(len(linked_deals)),
        "misconfigured_deals_found": int(len(misconfigured)),
        "prevention_owner": owner_by_cause.get(root_cause, "CX PM"),
        "due_date": due,
        "proposed_action": "prevention_brief_and_upstream_fix",
        "brief_human_approval_required": False,
        "human_approval_required": True,
    }


# --- Persistent alert memory / deduplication -------------------------------
def register_alerts(out: Path, alerts, run_id: str) -> dict:
    state_path = out / "state.json"
    if state_path.exists():
        state = json.loads(state_path.read_text())
    else:
        state = {"runs": 0, "alerts": {}}
    now = utc_now()
    new_alerts = 0
    suppressed = 0
    for alert_type, subject in alerts:
        key = hashlib.sha256(f"{alert_type}:{subject}".encode()).hexdigest()
        existing = state["alerts"].get(key)
        if existing and existing.get("status") == "open":
            existing["last_seen"] = now
            existing["times_seen"] = int(existing.get("times_seen", 1)) + 1
            existing["last_run_id"] = run_id
            suppressed += 1
        else:
            state["alerts"][key] = {
                "alert_type": alert_type,
                "subject_ref": subject_ref(subject),
                "status": "open",
                "first_seen": now,
                "last_seen": now,
                "times_seen": 1,
                "last_run_id": run_id,
            }
            new_alerts += 1
    state["runs"] = int(state.get("runs", 0)) + 1
    state["last_run_id"] = run_id
    state["last_run_at"] = now
    out.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2))
    return {
        "alerts_evaluated": int(len(alerts)),
        "new_alerts": int(new_alerts),
        "duplicate_open_alerts_suppressed": int(suppressed),
        "open_alerts_in_state": int(sum(1 for a in state["alerts"].values() if a.get("status") == "open")),
        "state_runs": int(state["runs"]),
    }


def write_failure_digest(out: Path, error: Exception):
    out.mkdir(parents=True, exist_ok=True)
    (out / "digest.md").write_text(
        "# EQT Nervous System — stakeholder digest\n\n"
        "## ⚠️ Run failed\n\n"
        f"The prototype did not complete: `{type(error).__name__}: {error}`\n\n"
        "No findings from this run should be used. Fix the source/agent failure "
        "and rerun; persistent alert state was not advanced by this failure.\n")
    (out / "error.json").write_text(json.dumps({
        "status": "failed", "error_type": type(error).__name__,
        "error": str(error), "failed_at": utc_now()}, indent=2))


def orchestrate(frames: dict, out: Path) -> dict:
    run_id = uuid.uuid4().hex[:16]
    trace = []
    bus = EventBus(trace)
    chained_parts = []
    order_result = {}
    reaudit_rows = []

    deal_queue, deal_stats = run_with_retry(
        "deal_quality_gate", lambda: deal_quality_gate(frames["deals"], frames["orders"]), trace)
    trace.append({"event_type": "agent_completed", "triggered_by": "scheduled_scan",
                  "source_agent": "deal_quality_gate", "destination_agent": "orchestrator",
                  "evidence": deal_stats, "result": {"queue_rows": int(len(deal_queue))},
                  "status": "completed"})

    merchant_queue, merchant_stats = run_with_retry(
        "merchant_enforcement",
        lambda: merchant_enforcement(frames["merchants"], frames["orders"]), trace)
    trace.append({"event_type": "agent_completed", "triggered_by": "scheduled_scan",
                  "source_agent": "merchant_enforcement", "destination_agent": "orchestrator",
                  "evidence": merchant_stats, "result": {"queue_rows": int(len(merchant_queue))},
                  "status": "completed"})

    def handle_critical_merchant(event):
        merchant_id = event["payload"]["merchant_id"]
        audited = run_with_retry(
            "deal_quality_gate",
            lambda: audit_deals_for_merchant(frames["deals"], frames["orders"], merchant_id), trace)
        if len(audited):
            chained_parts.append(audited)
        return {"trace_result": {"misconfigured_deals_found": int(len(audited))}}

    def handle_affected_deals(event):
        queue, stats = run_with_retry(
            "order_impact",
            lambda: order_impact(event["payload"]["deals"], frames["orders"], frames["cs_contacts"]),
            trace)
        order_result["queue"] = queue
        order_result["stats"] = stats
        return {"trace_result": stats}

    def handle_root_cause(event):
        row = run_with_retry(
            "deal_quality_reaudit",
            lambda: prevention_reaudit(event["payload"]["root_cause"], frames), trace)
        reaudit_rows.append(row)
        return {"trace_result": {k: row[k] for k in
                ["escalations", "merchants_linked", "deals_reaudited", "misconfigured_deals_found"]}}

    bus.subscribe("critical_merchant_detected", "deal_quality_gate", handle_critical_merchant)
    bus.subscribe("affected_deals_detected", "order_impact", handle_affected_deals)
    bus.subscribe("repeat_root_cause_threshold", "deal_quality_reaudit", handle_root_cause)

    # Merchant findings invoke scoped deal audits, one event per merchant.
    for _, row in merchant_queue.iterrows():
        bus.publish(
            "critical_merchant_detected", "merchant_enforcement",
            {"merchant_id": row["merchant_id"]},
            {"subject_ref": subject_ref(row["merchant_id"]),
             "active_deals": int(row["active_deals"]),
             "proposed_action": row["proposed_action"]},
            triggered_by="merchant_enforcement_finding")
    bus.dispatch_all()

    chained = (pd.concat(chained_parts, ignore_index=True).drop_duplicates("deal_id")
               if chained_parts else deal_queue.iloc[0:0].copy())
    chained = chained.sort_values("priority_score", ascending=False).copy()
    chained["proposed_action"] = "escalate:merchant_critical_and_deal_misconfigured"
    chained["human_approval_required"] = True

    # The affected-deal finding invokes Order Impact (orders + CS contacts).
    bus.publish(
        "affected_deals_detected", "deal_quality_gate", {"deals": chained},
        {"affected_deals": int(len(chained)),
         "merchants_in_chain": int(chained["merchant_id"].nunique()) if len(chained) else 0},
        triggered_by="critical_merchant_deal_audit")
    bus.dispatch_all()
    order_queue = order_result.get("queue", pd.DataFrame())
    order_stats = order_result.get("stats", {})

    causes, intents, prev_stats = run_with_retry(
        "prevention_engine",
        lambda: prevention_engine(frames["escalations"], frames["chatbot_sessions"]), trace)
    trace.append({"event_type": "agent_completed", "triggered_by": "scheduled_scan",
                  "source_agent": "prevention_engine", "destination_agent": "orchestrator",
                  "evidence": prev_stats, "result": {"root_causes": int(len(causes))},
                  "status": "completed"})

    threshold_causes = causes[
        (causes["share_of_escalations"] >= PREVENTION_SHARE_THRESHOLD)
        & (causes["repeat_share"] >= PREVENTION_REPEAT_THRESHOLD)
        & (causes["preventable_share"] >= PREVENTION_PREVENTABLE_THRESHOLD)]
    for _, row in threshold_causes.iterrows():
        bus.publish(
            "repeat_root_cause_threshold", "prevention_engine",
            {"root_cause": row["root_cause"]},
            {"root_cause": row["root_cause"], "escalations": int(row["escalations"]),
             "share_of_escalations": round(float(row["share_of_escalations"]), 4),
             "repeat_share": round(float(row["repeat_share"]), 4),
             "preventable_share": round(float(row["preventable_share"]), 4)},
            triggered_by="prevention_threshold_crossed")
    bus.dispatch_all()
    reaudit = pd.DataFrame(reaudit_rows)

    alerts = (
        [("critical_merchant", x) for x in merchant_queue["merchant_id"]]
        + [("chained_deal", x) for x in chained["deal_id"]]
        + [("order_review", x) for x in order_queue.get("order_id", [])]
        + [("repeat_root_cause", x) for x in threshold_causes["root_cause"]]
        + [("chatbot_guardrail", x) for x in intents["intent_detected"]]
    )
    memory_stats = register_alerts(out, alerts, run_id)
    trace.append({"event_type": "alert_memory_updated", "triggered_by": "run_completion",
                  "source_agent": "orchestrator", "destination_agent": "alert_memory",
                  "evidence": memory_stats, "result": memory_stats, "status": "completed"})

    out.mkdir(parents=True, exist_ok=True)
    deal_queue.to_csv(out / "action_queue_deals.csv", index=False)
    merchant_queue.to_csv(out / "action_queue_merchants.csv", index=False)
    chained.to_csv(out / "action_queue_chained_escalations.csv", index=False)
    order_queue.to_csv(out / "action_queue_order_impact.csv", index=False)
    causes.to_csv(out / "prevention_root_causes.csv", index=False)
    intents.to_csv(out / "prevention_chatbot_intents.csv", index=False)
    reaudit.to_csv(out / "prevention_reaudit_queue.csv", index=False)

    summary = {**deal_stats, **merchant_stats, **prev_stats,
               "chained_deals_escalated": int(len(chained)),
               "merchants_in_chain": int(chained["merchant_id"].nunique()) if len(chained) else 0,
               **order_stats,
               "prevention_threshold_events": int(len(threshold_causes)),
               "prevention_reaudits_completed": int(len(reaudit)),
               **memory_stats, "run_id": run_id}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    (out / "audit_trace.json").write_text(json.dumps(trace, indent=2))

    report = f"""# EQT Nervous System - prototype run

Sample data only (6 CSVs, {sum(len(f) for f in frames.values()):,} rows). Figures describe the sample, not the company.

## What the agents found
- **Deal Quality Gate:** {deal_stats['misconfigured_deals']:,} misconfigured Final Sale deals
  ({deal_stats['misconfigured_share_of_final_sale']:.1%} of Final Sale), with
  ${deal_stats['refund_usd_on_misconfigured']:,.0f} of observed refund exposure in the sample.
  Exposure is not proof that every refund was caused by the misconfiguration.
- **Merchant Enforcement:** {merchant_stats['critical_still_active']} of {merchant_stats['critical_merchants']}
  critical-trajectory merchants are still active, with {merchant_stats['active_deals_of_critical_active']:,} active deals.
- **Prevention Engine:** top 5 root causes = {prev_stats['top5_root_cause_share']:.1%} of escalations;
  {prev_stats['preventable_share']:.1%} were preventable. Chatbot deflects
  {prev_stats['chatbot_deflection_rate']:.1%} of sessions, but
  {prev_stats['false_deflection_share_of_deflected']:.1%} of deflections are false.

## Agents calling agents (L9 in miniature)
1. Merchant Enforcement emitted {len(merchant_queue)} `critical_merchant_detected` events.
   Each event invoked a scoped Deal Quality audit; **{len(chained):,} deals** were escalated.
2. That affected-deal finding invoked **Order Impact**, which reviewed
   {order_stats.get('orders_on_affected_deals', 0):,} orders and
   {order_stats.get('contacts_on_affected_orders', 0):,} CS contacts and queued
   **{order_stats.get('orders_requiring_review', 0):,} orders** for human review.
3. Prevention emitted {len(threshold_causes)} `repeat_root_cause_threshold` events;
   each invoked a linked deal/merchant re-audit and prevention brief.

See `audit_trace.json` for the causal chain (`triggered_by`, source and
destination agent, evidence and result for every dispatch).

## Memory and deduplication
This run evaluated {memory_stats['alerts_evaluated']:,} alerts:
{memory_stats['new_alerts']:,} new and
{memory_stats['duplicate_open_alerts_suppressed']:,} duplicates of already-open
alerts suppressed. State persists in `state.json` using hashed alert keys.

## Guardrail
Every action that pauses a merchant, changes a deal policy, reviews a refund,
contacts a customer, fixes an upstream process or changes a chatbot guardrail
is emitted with `human_approval_required = true`. Informational prevention
briefs are the only exception. The system proposes; a person approves.
"""
    (out / "report.md").write_text(report)

    digest = f"""# EQT Nervous System — stakeholder digest

**Status:** completed · **Run:** `{run_id}` · **Sample only, not company totals**

## Decisions waiting for human approval
- {len(chained):,} chained deals (critical merchant + misconfigured deal)
- {order_stats.get('orders_requiring_review', 0):,} orders/customers for resolution or refund review
- {len(merchant_queue):,} critical-but-active merchants with graduated consequences
- {len(reaudit):,} prevention briefs with upstream fixes

## Headline evidence
- {deal_stats['misconfigured_deals']:,} misconfigured Final Sale deals
  ({deal_stats['misconfigured_share_of_final_sale']:.1%}); observed refund exposure
  ${deal_stats['refund_usd_on_misconfigured']:,.0f}
- {merchant_stats['critical_still_active']}/{merchant_stats['critical_merchants']} critical merchants still active;
  {merchant_stats['active_deals_of_critical_active']:,} live deals
- Top 5 root causes: {prev_stats['top5_root_cause_share']:.1%} of escalations;
  {prev_stats['preventable_share']:.1%} preventable
- False chatbot deflections: {prev_stats['false_deflection_share_of_deflected']:.1%} of deflections

## Alert memory
{memory_stats['new_alerts']:,} new alerts; {memory_stats['duplicate_open_alerts_suppressed']:,}
already-open duplicates suppressed; {memory_stats['open_alerts_in_state']:,} open alerts in state.

No costly, merchant-facing, customer-facing or guardrail-changing action was
executed automatically. Queues are proposals pending human approval.
"""
    (out / "digest.md").write_text(digest)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, help="Folder containing the 6 CSVs")
    parser.add_argument("--out", default="output", help="Output folder")
    args = parser.parse_args(argv)
    out = Path(args.out)
    trace = []
    try:
        frames = load(Path(args.data), trace)
        summary = orchestrate(frames, out)
    except Exception as exc:
        write_failure_digest(out, exc)
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        print(f"Failure digest written to {out / 'digest.md'}", file=sys.stderr)
        return 2
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
