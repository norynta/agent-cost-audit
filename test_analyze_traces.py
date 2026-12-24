#!/usr/bin/env python3
"""Unit tests for Norynta AI deterministic agent trace-cost analyzer."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from analyze_traces import (
    analyze_flex_csv,
    analyze_jsonl,
    analyze_jsonl_text,
    analyze_resolution_csv,
    evaluate_48h_demand_gate,
    evaluate_48h_robotics_gate,
    evaluate_dec29_stop_rule,
    render_markdown,
)


class TestAnalyzeTraces(unittest.TestCase):
    def test_jsonl_retry_loop_failure_tax_and_overprovisioning(self) -> None:
        rows = [
            # Trace 1: 4 calls to search_docs (3rd & 4th = retry loop waste = $0.80)
            {"trace_id": "t-loop", "tool_name": "search_docs", "cost_usd": 0.40, "status": "ok"},
            {"trace_id": "t-loop", "tool_name": "search_docs", "cost_usd": 0.40, "status": "ok"},
            {"trace_id": "t-loop", "tool_name": "search_docs", "cost_usd": 0.40, "status": "ok"},
            {"trace_id": "t-loop", "tool_name": "search_docs", "cost_usd": 0.40, "status": "ok"},
            # Trace 2: Failed trace ($2.00 full failure tax)
            {"trace_id": "t-fail", "tool_name": "sql_query", "cost_usd": 2.00, "status": "error"},
            # Trace 3: Frontier model on trivial span (claude-opus-4, 200 in, 50 out, no tool)
            {"trace_id": "t-over", "model": "claude-opus-4", "input_tokens": 200, "output_tokens": 50, "cost_usd": 1.00, "status": "ok"},
            # Trace 4: Clean trace (no waste)
            {"trace_id": "t-clean", "model": "gpt-4o-mini", "input_tokens": 300, "output_tokens": 80, "cost_usd": 0.05, "status": "ok"},
        ]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "traces.jsonl"
            p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            res = analyze_jsonl(p, window_days=7, audit_fee_usd=999.0)

        self.assertEqual(res.total_records, 7)
        self.assertEqual(res.total_sessions, 4)
        self.assertAlmostEqual(res.total_spend_usd, 4.65, places=2)
        self.assertAlmostEqual(res.breakdown["retry_loop_waste_usd"], 0.80, places=2)
        self.assertAlmostEqual(res.breakdown["failed_trace_tax_usd"], 2.00, places=2)
        self.assertAlmostEqual(res.breakdown["model_overprovisioning_usd"], 0.80, places=2)
        self.assertAlmostEqual(res.recoverable_waste_usd, 3.60, places=2)
        self.assertFalse(res.passes_3x_fee_bar)  # $3.60 * 365/7 = $187.71 < $2,997

    def test_cost_per_successful_task(self) -> None:
        rows = [
            {"trace_id": "won", "cost_usd": 1.00, "status": "ok", "trace_outcome": "success"},
            {"trace_id": "lost", "cost_usd": 2.00, "status": "ok", "trace_outcome": "failed"},
            {"trace_id": "crashed", "cost_usd": 3.00, "status": "error"},
            {"trace_id": "unknown", "cost_usd": 4.00, "status": "ok"},
        ]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.jsonl"
            p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            res = analyze_jsonl(p)
            p.write_text(json.dumps(rows[2]), encoding="utf-8")
            none_ok = analyze_jsonl(p)
        # All $10 of spend is divided by the two tasks that did not fail.
        self.assertEqual((res.successful_tasks, res.tasks_without_outcome), (2, 1))
        self.assertEqual(res.cost_per_successful_task_usd, 5.00)
        self.assertIn("1 had no recorded outcome", render_markdown(res))
        self.assertIsNone(none_ok.cost_per_successful_task_usd)
        stopped = [{"trace_id": "b", "cost_usd": 1.0, "status": "ok"}, {"trace_id": "b", "cost_usd": 0, "status": "blocked"}]
        finished = stopped + [{"trace_id": "b", "cost_usd": 0, "status": "ok", "trace_outcome": "success"}]
        for spans, want in ((stopped, 0), (finished, 1)):
            text = "\n".join(json.dumps(r) for r in spans)
            self.assertEqual(analyze_jsonl_text(text).successful_tasks, want)
        self.assertIn("no successful tasks", render_markdown(none_ok))

    def test_jsonl_no_double_counting_on_failed_loop(self) -> None:
        rows = [
            {"trace_id": "t-both", "tool_name": "crm_sync", "cost_usd": 1.00, "status": "ok"},
            {"trace_id": "t-both", "tool_name": "crm_sync", "cost_usd": 1.00, "status": "ok"},
            {"trace_id": "t-both", "tool_name": "crm_sync", "cost_usd": 1.00, "status": "error"},
        ]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "traces.jsonl"
            p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            res = analyze_jsonl(p, window_days=7, audit_fee_usd=999.0)

        # Total waste must never exceed total spend ($3.00)
        self.assertAlmostEqual(res.total_spend_usd, 3.00, places=2)
        self.assertAlmostEqual(res.recoverable_waste_usd, 3.00, places=2)
        self.assertAlmostEqual(res.breakdown["retry_loop_waste_usd"], 1.00, places=2)
        self.assertAlmostEqual(res.breakdown["failed_trace_tax_usd"], 2.00, places=2)

    def test_flex_csv_default_credit_pricing_and_3x_pass(self) -> None:
        csv_text = (
            "session_id,action_type,credits_used,unit_cost_usd,outcome_status,crm_record_updated\n"
            "s1,lookup_order,20,,abandoned,false\n"
            "s1,lookup_order,20,,abandoned,false\n"
            "s1,lookup_order,20,,abandoned,false\n"
            "s2,update_case,20,100.00,abandoned,false\n"
            "s3,update_case,20,50.00,completed,true\n"
        )
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "flex.csv"
            p.write_text(csv_text, encoding="utf-8")
            res = analyze_flex_csv(p, window_days=7, audit_fee_usd=999.0)

        # s1: 3 * $0.10 = $0.30 (0.10 redundant + 0.20 abandoned); s2: $100 abandoned; s3: $50 clean
        self.assertAlmostEqual(res.total_spend_usd, 150.30, places=2)
        self.assertAlmostEqual(res.recoverable_waste_usd, 100.30, places=2)
        self.assertTrue(res.passes_3x_fee_bar)  # $100.30 * 365/7 = $5,229.93 >= $2,997

    def test_resolution_csv_reopened_and_escalated(self) -> None:
        csv_text = (
            "conversation_id,billed_usd,vendor_status,customer_reopened_within_72h,human_escalated\n"
            "c1,1.50,resolved,true,false\n"
            "c2,1.50,resolved,false,true\n"
            "c3,1.50,resolved,false,false\n"
            "c4,0.99,resolved,true,true\n"
        )
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "res.csv"
            p.write_text(csv_text, encoding="utf-8")
            res = analyze_resolution_csv(p, window_days=7, audit_fee_usd=999.0)

        self.assertAlmostEqual(res.total_spend_usd, 5.49, places=2)
        self.assertAlmostEqual(res.breakdown["false_positive_reopened_72h_usd"], 2.49, places=2)
        self.assertAlmostEqual(res.breakdown["billed_after_human_escalation_usd"], 1.50, places=2)
        self.assertAlmostEqual(res.recoverable_waste_usd, 3.99, places=2)
        md = render_markdown(res, label="SYNTHETIC TEST")
        self.assertIn("DISCLAIMER:", md)
        self.assertIn("SYNTHETIC TEST", md)

    def test_dec29_stop_rule_trigger(self) -> None:
        stop = evaluate_dec29_stop_rule(qualified_conversations=20, prepaid_audits=0)
        self.assertTrue(stop["trigger_fallback"])
        self.assertEqual(stop["decision"], "STOP_HOME_SERVICE_AND_TRIGGER_48H_AGENT_COST_TEST")

        short = evaluate_dec29_stop_rule(qualified_conversations=19, prepaid_audits=0)
        self.assertFalse(short["trigger_fallback"])
        self.assertEqual(short["decision"], "INSUFFICIENT_REACH")

        won = evaluate_dec29_stop_rule(qualified_conversations=20, prepaid_audits=1)
        self.assertFalse(won["trigger_fallback"])
        self.assertEqual(won["decision"], "CONTINUE_OR_DELIVER_PILOT")

    def test_48h_demand_gate_and_unit_metrics(self) -> None:
        go = evaluate_48h_demand_gate(
            paid_checkouts=2,
            booked_audit_calls=1,
            leads_contacted=100,
            positive_replies=10,
            paid_revenue_usd=1998.0,
            successful_outcomes=2,
            audit_fee_usd=999.0,
            total_spend_usd=5000.0,
            recoverable_waste_usd=1500.0,
            window_days=7,
        )
        self.assertEqual(go["verdict"], "GO")
        self.assertAlmostEqual(go["paid_invoices_per_outcome"], 1.0, places=4)
        self.assertAlmostEqual(go["cost_delta_pct"], 30.0, places=2)
        self.assertLess(go["payback_months"], 1.0)

        iterate = evaluate_48h_demand_gate(
            paid_checkouts=0,
            booked_audit_calls=0,
            leads_contacted=50,
            positive_replies=4,
            paid_revenue_usd=0.0,
            successful_outcomes=0,
        )
        self.assertEqual(iterate["verdict"], "ITERATE")

        kill = evaluate_48h_demand_gate(
            paid_checkouts=0,
            booked_audit_calls=0,
            leads_contacted=100,
            positive_replies=2,
            paid_revenue_usd=0.0,
            successful_outcomes=0,
        )
        self.assertEqual(kill["verdict"], "KILL")

        rob_go = evaluate_48h_robotics_gate(labs_prepaid_willing=2, supply_rigs_confirmed=5, labs_demand_interest=4)
        self.assertEqual(rob_go["verdict"], "GO")
        rob_kill = evaluate_48h_robotics_gate(labs_prepaid_willing=0, supply_rigs_confirmed=1, labs_demand_interest=0, labs_contacted=25)
        self.assertEqual(rob_kill["verdict"], "KILL")


if __name__ == "__main__":
    unittest.main()
