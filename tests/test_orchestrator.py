import json
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator


def synthetic_frames():
    merchants = pd.DataFrame([
        {"merchant_id": "M1", "category": "food", "country": "ES", "status": "active",
         "active_deals": 2, "avg_rating": 2.5, "quality_trajectory": "critical",
         "contact_rate_per_order": 0.5, "refund_rate_per_order": 0.4, "avg_response_days": 6},
        {"merchant_id": "M2", "category": "food", "country": "ES", "status": "active",
         "active_deals": 1, "avg_rating": 4.8, "quality_trajectory": "stable",
         "contact_rate_per_order": 0.05, "refund_rate_per_order": 0.02, "avg_response_days": 1},
    ])
    deals = pd.DataFrame([
        {"deal_id": "D1", "merchant_id": "M1", "category": "food", "country": "ES",
         "sale_policy": "final_sale", "is_final_sale_misconfigured": True,
         "defect_probability_score": 0.9, "units_sold_30d": 10},
        {"deal_id": "D2", "merchant_id": "M2", "category": "food", "country": "ES",
         "sale_policy": "refundable", "is_final_sale_misconfigured": False,
         "defect_probability_score": 0.1, "units_sold_30d": 5},
    ])
    orders = pd.DataFrame([
        {"order_id": "O1", "deal_id": "D1", "merchant_id": "M1", "category": "food",
         "country": "ES", "order_amount_usd": 50, "is_refunded": False,
         "refund_type": "denied", "refund_amount_usd": 0, "is_redeemed": False},
        {"order_id": "O2", "deal_id": "D2", "merchant_id": "M2", "category": "food",
         "country": "ES", "order_amount_usd": 30, "is_refunded": False,
         "refund_type": None, "refund_amount_usd": 0, "is_redeemed": True},
    ])
    contacts = pd.DataFrame([
        {"contact_id": "C1", "order_id": "O1", "deal_id": "D1", "merchant_id": "M1",
         "resolution_outcome": "unresolved", "internal_transfers": 2, "was_reopened": True},
    ])
    escalations = pd.DataFrame([
        {"escalation_id": f"E{i}", "order_id": "O1", "merchant_id": "M1",
         "category": "food", "escalation_date": "2026-03-01",
         "root_cause": "Final Sale misconfiguration",
         "is_repeat_root_cause": True, "was_preventable": True, "resolution_days": 5}
        for i in range(10)
    ])
    chatbot = pd.DataFrame([
        {"intent_detected": "refund_request", "was_deflected": True, "is_false_deflection": True},
        {"intent_detected": "refund_request", "was_deflected": True, "is_false_deflection": False},
    ])
    return {"merchants": merchants, "deals": deals, "orders": orders,
            "cs_contacts": contacts, "escalations": escalations,
            "chatbot_sessions": chatbot}


class L9PrototypeTests(unittest.TestCase):
    def test_agents_trigger_agents_and_alerts_deduplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "output"
            first = orchestrator.orchestrate(synthetic_frames(), out)
            second = orchestrator.orchestrate(synthetic_frames(), out)

            self.assertEqual(first["chained_deals_escalated"], 1)
            self.assertEqual(first["orders_requiring_review"], 1)
            self.assertEqual(first["prevention_threshold_events"], 1)
            self.assertGreater(first["new_alerts"], 0)
            self.assertEqual(second["new_alerts"], 0)
            self.assertEqual(second["duplicate_open_alerts_suppressed"],
                             second["alerts_evaluated"])

            trace = json.loads((out / "audit_trace.json").read_text())
            event_types = {entry["event_type"] for entry in trace}
            self.assertTrue({
                "critical_merchant_detected", "affected_deals_detected",
                "repeat_root_cause_threshold"}.issubset(event_types))
            for entry in trace:
                if entry["event_type"].endswith(("detected", "threshold")):
                    self.assertIn("triggered_by", entry)
                    self.assertIn("source_agent", entry)
                    self.assertIn("destination_agent", entry)
                    self.assertIn("evidence", entry)
                    self.assertIn("result", entry)

            order_queue = pd.read_csv(out / "action_queue_order_impact.csv")
            self.assertTrue(order_queue["human_approval_required"].all())
            causes = pd.read_csv(out / "prevention_root_causes.csv")
            self.assertTrue(causes["human_approval_required"].all())
            self.assertFalse(causes["brief_human_approval_required"].any())
            self.assertTrue((out / "digest.md").exists())
            self.assertTrue((out / "state.json").exists())

    def test_retry_recovers_from_transient_failure(self):
        attempts = {"count": 0}
        trace = []

        def flaky():
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise OSError("temporary")
            return "ok"

        self.assertEqual(orchestrator.run_with_retry("agent", flaky, trace), "ok")
        self.assertEqual(trace[0]["event_type"], "agent_retry")

    def test_missing_source_writes_failure_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "output"
            code = orchestrator.main(["--data", str(Path(tmp) / "missing"), "--out", str(out)])
            self.assertEqual(code, 2)
            self.assertIn("Run failed", (out / "digest.md").read_text())
            self.assertTrue((out / "error.json").exists())


if __name__ == "__main__":
    unittest.main()
