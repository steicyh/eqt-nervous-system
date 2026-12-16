#!/usr/bin/env python3
"""Generate a tiny SYNTHETIC dataset with the same schema the orchestrator
expects, so the pipeline can be smoke-tested without the confidential case
data. Figures from this data are illustrative only.

Usage:
    python3 make_sample_data.py --out sample_data
"""
import argparse
import random
from pathlib import Path

import pandas as pd

random.seed(42)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="sample_data", help="Output folder")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    merchants = pd.DataFrame([
        {
            "merchant_id": f"M{i:03d}",
            "category": random.choice(["food", "beauty", "travel", "retail"]),
            "country": random.choice(["US", "GB", "DE"]),
            "active_deals": random.randint(1, 30),
            "avg_rating": round(random.uniform(2.5, 5.0), 2),
            "contact_rate_per_order": round(random.uniform(0.05, 0.6), 3),
            "refund_rate_per_order": round(random.uniform(0.01, 0.3), 3),
            "avg_response_days": round(random.uniform(1, 14), 1),
            "quality_trajectory": random.choice(["stable", "declining", "critical"]),
            "status": random.choice(["active", "active", "paused"]),
        }
        for i in range(1, 41)
    ])

    deals = pd.DataFrame([
        {
            "deal_id": f"D{i:04d}",
            "merchant_id": random.choice(merchants["merchant_id"]),
            "category": random.choice(["food", "beauty", "travel", "retail"]),
            "country": random.choice(["US", "GB", "DE"]),
            "sale_policy": random.choice(["final_sale", "standard_refund"]),
            "is_final_sale_misconfigured": random.choice([True, False, False]),
            "defect_probability_score": round(random.random(), 3),
            "units_sold_30d": random.randint(0, 500),
        }
        for i in range(1, 201)
    ])

    orders = pd.DataFrame([
        {
            "order_id": f"O{i:05d}",
            "deal_id": random.choice(deals["deal_id"]),
            "merchant_id": random.choice(merchants["merchant_id"]),
            "refund_amount_usd": round(random.choice([0, 0, 0, 25, 60, 120]), 2),
        }
        for i in range(1, 1001)
    ])

    cs_contacts = pd.DataFrame([
        {"contact_id": f"C{i:05d}", "order_id": random.choice(orders["order_id"])}
        for i in range(1, 301)
    ])

    escalations = pd.DataFrame([
        {
            "escalation_id": f"E{i:04d}",
            "root_cause": random.choice([
                "merchant_closed_no_refund_path", "booking_sync_failure",
                "expired_voucher_policy_ambiguity", "final_sale_misconfigured",
                "duplicate_charge", "other",
            ]),
            "is_repeat_root_cause": random.choice([True, True, False]),
            "was_preventable": random.choice([True, True, True, False]),
            "resolution_days": random.randint(1, 21),
        }
        for i in range(1, 201)
    ])

    chatbot = pd.DataFrame([
        {
            "session_id": f"S{i:05d}",
            "intent_detected": random.choice([
                "voucher_question", "merchant_complaint", "refund_status", "other",
            ]),
            "was_deflected": (d := random.random() < 0.68),
            "is_false_deflection": d and random.random() < 0.25,
        }
        for i in range(1, 501)
    ])

    for name, frame in [
        ("deals", deals), ("merchants", merchants), ("orders", orders),
        ("cs_contacts", cs_contacts), ("escalations", escalations),
        ("chatbot_sessions", chatbot),
    ]:
        frame.to_csv(out / f"{name}.csv", index=False)
    print(f"Synthetic sample data written to {out}/ (illustrative only)")


if __name__ == "__main__":
    main()
