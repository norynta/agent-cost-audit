#!/usr/bin/env python3
"""Comprehensive tests for agent-cost-audit CLI, edge cases, GitHub Action, and static demo."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import agent_cost_audit
import analyze_traces

ROOT_DIR = Path(__file__).resolve().parent.parent


class TestPackageAndAnalyzerEdgeCases(unittest.TestCase):
    def test_package_exports_and_shim_parity(self) -> None:
        expected_symbols = {
            "AuditSummary",
            "ZERO_LIABILITY_DISCLAIMER",
            "CTA_MCPGATE_URL",
            "CTA_AUDIT_OFFER",
            "MODEL_PRICING_PER_1M",
            "FRONTIER_MODELS",
            "FAST_MODEL_HINTS",
            "FAST_MODEL_DISCOUNT",
            "analyze_jsonl",
            "analyze_jsonl_text",
            "analyze_flex_csv",
            "analyze_flex_csv_text",
            "analyze_resolution_csv",
            "analyze_resolution_csv_text",
            "render_markdown",
            "render_json",
            "evaluate_dec29_stop_rule",
            "evaluate_48h_demand_gate",
            "evaluate_48h_robotics_gate",
            "get_sample_trace_path",
            "main",
            "__version__",
        }
        self.assertTrue(expected_symbols.issubset(set(agent_cost_audit.__all__)))
        self.assertEqual(set(agent_cost_audit.__all__), set(analyze_traces.__all__))
        for sym in expected_symbols:
            self.assertIs(getattr(agent_cost_audit, sym), getattr(analyze_traces, sym))

    def test_bundled_sample_is_byte_identical(self) -> None:
        sample = ROOT_DIR / "sample_data" / "synthetic_otel_7d.jsonl"
        packaged = agent_cost_audit.get_sample_trace_path()
        self.assertTrue(packaged.is_file())
        self.assertEqual(sample.read_bytes(), packaged.read_bytes())

    def test_pyproject_toml_zero_dependencies(self) -> None:
        text = (ROOT_DIR / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('name = "agent-cost-audit"', text)
        self.assertIn(f'version = "{agent_cost_audit.__version__}"', text)
        self.assertIn('requires-python = ">=3.9"', text)
        self.assertIn("dependencies = []", text)
        self.assertIn('agent-cost-audit = "agent_cost_audit.cli:main"', text)
        self.assertIn('agent_cost_audit = ["data/*.jsonl"]', text)

    def test_validation_errors(self) -> None:
        with self.assertRaises(ValueError):
            agent_cost_audit.analyze_jsonl_text("", window_days=0, audit_fee_usd=999.0)
        with self.assertRaises(ValueError):
            agent_cost_audit.analyze_jsonl_text("", window_days=7, audit_fee_usd=-1.0)
        with self.assertRaises(ValueError):
            agent_cost_audit.analyze_jsonl_text("", window_days=True, audit_fee_usd=999.0)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            agent_cost_audit.analyze_jsonl_text("", window_days=7, audit_fee_usd=float("nan"))

        with tempfile.TemporaryDirectory() as d:
            bad_utf8 = Path(d) / "bad.jsonl"
            bad_utf8.write_bytes(b"\xff\xfe\x00\x01")
            with self.assertRaises(ValueError):
                agent_cost_audit.analyze_jsonl(bad_utf8)

        with self.assertRaisesRegex(ValueError, "line 2"):
            agent_cost_audit.analyze_jsonl_text('{"trace_id":"t1"}\n{not-json}\n')

        with self.assertRaisesRegex(ValueError, "line 2"):
            agent_cost_audit.analyze_jsonl_text('{"trace_id":"t1"}\n[1, 2, 3]\n')

        with self.assertRaises(ValueError):
            agent_cost_audit.analyze_flex_csv_text("")
        with self.assertRaises(ValueError):
            agent_cost_audit.analyze_flex_csv_text("session_id,credits_used\ns1,20\n")
        with self.assertRaises(ValueError):
            agent_cost_audit.analyze_flex_csv_text("session_id,action_type\ns1,lookup\n")
        with self.assertRaises(ValueError):
            agent_cost_audit.analyze_resolution_csv_text("")
        with self.assertRaises(ValueError):
            agent_cost_audit.analyze_resolution_csv_text("conversation_id,vendor_status\nc1,resolved\n")

    def test_empty_inputs_and_zero_fee_guard(self) -> None:
        empty_jsonl = agent_cost_audit.analyze_jsonl_text("\n   \n", window_days=7, audit_fee_usd=0.0)
        self.assertEqual(empty_jsonl.total_records, 0)
        self.assertEqual(empty_jsonl.total_sessions, 0)
        self.assertEqual(empty_jsonl.total_spend_usd, 0.0)
        self.assertFalse(empty_jsonl.passes_3x_fee_bar)

        empty_flex = agent_cost_audit.analyze_flex_csv_text(
            "session_id,action_type,credits_used,unit_cost_usd,outcome_status,crm_record_updated\n",
            window_days=7,
            audit_fee_usd=0.0,
        )
        self.assertEqual(empty_flex.total_records, 0)
        self.assertEqual(empty_flex.total_spend_usd, 0.0)
        self.assertFalse(empty_flex.passes_3x_fee_bar)

        empty_res = agent_cost_audit.analyze_resolution_csv_text(
            "conversation_id,billed_usd,customer_reopened_within_72h,human_escalated\n",
            window_days=7,
            audit_fee_usd=0.0,
        )
        self.assertEqual(empty_res.total_records, 0)
        self.assertEqual(empty_res.total_spend_usd, 0.0)
        self.assertFalse(empty_res.passes_3x_fee_bar)

    def test_recovered_trace_override_and_longest_key_pricing(self) -> None:
        rows = [
            # gpt-4o-mini (1,000,000 in @ $0.15, 0 out) + error span overridden by trace_outcome=recovered
            {"trace_id": "t-rec", "model": "gpt-4o-mini", "input_tokens": 1_000_000, "output_tokens": 0, "status": "error"},
            {"trace_id": "t-rec", "model": "gpt-4o-mini", "input_tokens": 0, "output_tokens": 0, "status": "ok", "trace_outcome": "recovered"},
        ]
        summary = agent_cost_audit.analyze_jsonl_text("\n".join(json.dumps(r) for r in rows))
        self.assertAlmostEqual(summary.total_spend_usd, 0.15, places=2)
        self.assertAlmostEqual(summary.recoverable_waste_usd, 0.0, places=2)
        self.assertEqual(summary.breakdown["failed_trace_tax_usd"], 0.0)

    def test_render_json_and_markdown_cta(self) -> None:
        summary = agent_cost_audit.analyze_jsonl(agent_cost_audit.get_sample_trace_path(), window_days=7, audit_fee_usd=999.0)
        parsed = json.loads(agent_cost_audit.render_json(summary))
        self.assertEqual(parsed, summary.to_dict())
        md = agent_cost_audit.render_markdown(summary, label="SYNTHETIC DEMO")
        self.assertIn("## Next Steps", md)
        self.assertIn("https://mcpgate.norynta.com", md)
        self.assertIn("$999", md)
        self.assertIn("https://runtime.norynta.com/request/audit?utm_source=cli-report", md)
        self.assertIn("$83.25/month", md)
        self.assertNotIn("3x fee", md.lower())
        self.assertNotIn("request/audit", agent_cost_audit.render_markdown(summary, include_cta=False))
        self.assertIn(agent_cost_audit.ZERO_LIABILITY_DISCLAIMER, md)


class TestCliModes(unittest.TestCase):
    def test_demo_from_external_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            proc = subprocess.run(
                [sys.executable, "-m", "agent_cost_audit", "demo"],
                cwd=d,
                env={**os.environ, "PYTHONPATH": str(ROOT_DIR)},
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        for expected in [
            "$113.00",
            "$81.00",
            "$34.00",
            "$35.00",
            "$12.00",
            "$4,223.57/yr",
            "Projected Flagged Cost if the Sample Repeats",
            "$83.25/month",
            "https://mcpgate.norynta.com",
            "$999",
            "DISCLAIMER:",
        ]:
            self.assertIn(expected, proc.stdout)

    def test_audit_subcommand_and_shim_equivalence(self) -> None:
        sample = ROOT_DIR / "sample_data" / "synthetic_otel_7d.jsonl"
        proc_audit = subprocess.run(
            [sys.executable, "-m", "agent_cost_audit", "audit", str(sample), "--format", "jsonl", "--json"],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_audit.returncode, 0, msg=proc_audit.stderr)
        data = json.loads(proc_audit.stdout)
        self.assertEqual(data["total_spend_usd"], 113.0)
        self.assertEqual(data["recoverable_waste_usd"], 81.0)
        self.assertTrue(data["passes_3x_fee_bar"])

        proc_shim = subprocess.run(
            [sys.executable, "analyze_traces.py", "sample_data/synthetic_otel_7d.jsonl", "--format", "jsonl", "--label", "SYNTHETIC DEMO"],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_shim.returncode, 0, msg=proc_shim.stderr)
        self.assertIn("SYNTHETIC DEMO", proc_shim.stdout)
        self.assertIn("$4,223.57/yr", proc_shim.stdout)

    def test_literal_demo_and_audit_filenames_with_format(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            sample_text = (ROOT_DIR / "sample_data" / "synthetic_otel_7d.jsonl").read_text(encoding="utf-8")
            (tmp / "demo").write_text(sample_text, encoding="utf-8")
            (tmp / "audit").write_text(
                "conversation_id,billed_usd,customer_reopened_within_72h,human_escalated\nc1,1.50,true,false\n",
                encoding="utf-8",
            )

            proc_demo_file = subprocess.run(
                [sys.executable, "-m", "agent_cost_audit", "demo", "--format", "jsonl", "--json"],
                cwd=d,
                env={**os.environ, "PYTHONPATH": str(ROOT_DIR)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_demo_file.returncode, 0, msg=proc_demo_file.stderr)
            self.assertEqual(json.loads(proc_demo_file.stdout)["source_format"], "otel_langsmith_jsonl")

            proc_audit_file = subprocess.run(
                [sys.executable, "-m", "agent_cost_audit", "audit", "--format", "resolution_csv", "--json"],
                cwd=d,
                env={**os.environ, "PYTHONPATH": str(ROOT_DIR)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_audit_file.returncode, 0, msg=proc_audit_file.stderr)
            self.assertEqual(json.loads(proc_audit_file.stdout)["source_format"], "outcome_resolution_csv")

    def test_empty_args_json_plus_out_md_and_error_exit(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as cm:
                agent_cost_audit.main([])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("usage:", stderr.getvalue())

        with tempfile.TemporaryDirectory() as d:
            out_md = Path(d) / "report.md"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = agent_cost_audit.main(["demo", "--json", "--out-md", str(out_md)])
            self.assertEqual(rc, 0)
            self.assertTrue(out_md.is_file())
            self.assertIn("## Next Steps", out_md.read_text(encoding="utf-8"))
            parsed = json.loads(stdout.getvalue())
            self.assertEqual(parsed["total_spend_usd"], 113.0)

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc_missing = agent_cost_audit.main(["/nonexistent/file.jsonl", "--format", "jsonl"])
        self.assertEqual(rc_missing, 2)
        self.assertIn("error:", err_buf.getvalue())


class TestGithubActionAndWorkflow(unittest.TestCase):
    def _extract_action_bash(self) -> str:
        text = (ROOT_DIR / "action.yml").read_text(encoding="utf-8")
        marker = "      run: |\n"
        idx = text.index(marker) + len(marker)
        lines = []
        for line in text[idx:].splitlines():
            if line.startswith("        "):
                lines.append(line[8:])
            elif line.strip() == "":
                lines.append("")
            else:
                break
        return "\n".join(lines) + "\n"

    def test_action_and_workflow_structure(self) -> None:
        action_text = (ROOT_DIR / "action.yml").read_text(encoding="utf-8")
        for req in [
            'using: "composite"',
            "shell: bash",
            "trace-file:",
            "window-days:",
            "audit-fee:",
            "output-md:",
            "output-json:",
            "total-spend-usd:",
            "recoverable-waste-usd:",
            "annualized-recoverable-usd:",
            "passes-3x-fee-bar:",
            "report-md:",
            "report-json:",
        ]:
            self.assertIn(req, action_text)

        wf_text = (ROOT_DIR / ".github" / "workflows" / "agent-cost-audit.yml").read_text(encoding="utf-8")
        for req in [
            "actions/checkout@v4",
            "actions/setup-python@v5",
            "actions/upload-artifact@v4",
            "work/agent-cost-audit/pyproject.toml",
            "test_analyze_traces.py",
            'discover -s tests -p "test_*.py"',
            "agent-cost-audit-report.md",
            "agent-cost-audit-report.json",
        ]:
            self.assertIn(req, wf_text)
        self.assertNotIn("twine upload", wf_text)
        self.assertNotIn("wrangler deploy", wf_text)

    def test_action_bash_script_portability_and_empty_outputs(self) -> None:
        script = self._extract_action_bash()
        with tempfile.TemporaryDirectory() as d:
            workspace = Path(d)
            gh_output = workspace / "gh_output.txt"
            gh_summary = workspace / "gh_summary.md"

            # Case 1: Empty trace-file, empty output-md, empty output-json
            env1 = {
                **os.environ,
                "ACTION_PATH": str(ROOT_DIR),
                "INPUT_TRACE_FILE": "",
                "INPUT_FORMAT": "jsonl",
                "INPUT_WINDOW_DAYS": "7",
                "INPUT_AUDIT_FEE": "999",
                "INPUT_LABEL": "CI TEST",
                "INPUT_OUT_MD": "",
                "INPUT_OUT_JSON": "",
                "GITHUB_OUTPUT": str(gh_output),
                "GITHUB_STEP_SUMMARY": str(gh_summary),
            }
            p1 = subprocess.run(["bash", "-c", script], cwd=d, env=env1, capture_output=True, text=True, check=False)
            self.assertEqual(p1.returncode, 0, msg=p1.stderr)
            out1 = gh_output.read_text(encoding="utf-8")
            self.assertIn("total-spend-usd=113.0", out1)
            self.assertIn("passes-3x-fee-bar=true", out1)
            self.assertIn("report-md=\n", out1)
            self.assertIn("report-json=\n", out1)
            self.assertIn("https://mcpgate.norynta.com", gh_summary.read_text(encoding="utf-8"))

            # Case 2: Default trace-file from empty workspace, writing output files
            gh_output.write_text("", encoding="utf-8")
            gh_summary.write_text("", encoding="utf-8")
            env2 = {
                **os.environ,
                "ACTION_PATH": str(ROOT_DIR),
                "INPUT_TRACE_FILE": "sample_data/synthetic_otel_7d.jsonl",
                "INPUT_FORMAT": "jsonl",
                "INPUT_WINDOW_DAYS": "7",
                "INPUT_AUDIT_FEE": "999",
                "INPUT_LABEL": "DEFAULT FALLBACK",
                "INPUT_OUT_MD": "out.md",
                "INPUT_OUT_JSON": "out.json",
                "GITHUB_OUTPUT": str(gh_output),
                "GITHUB_STEP_SUMMARY": str(gh_summary),
            }
            p2 = subprocess.run(["bash", "-c", script], cwd=d, env=env2, capture_output=True, text=True, check=False)
            self.assertEqual(p2.returncode, 0, msg=p2.stderr)
            self.assertTrue((workspace / "out.md").is_file())
            self.assertTrue((workspace / "out.json").is_file())
            self.assertIn("report-md=out.md", gh_output.read_text(encoding="utf-8"))

            # Case 3: Missing custom trace-file fails clearly
            env3 = {**env2, "INPUT_TRACE_FILE": "missing_custom.jsonl"}
            p3 = subprocess.run(["bash", "-c", script], cwd=d, env=env3, capture_output=True, text=True, check=False)
            self.assertNotEqual(p3.returncode, 0)
            self.assertIn("trace-file not found", p3.stderr)


class TestStaticBrowserDemo(unittest.TestCase):
    def test_index_html_self_contained_and_no_stripe_links(self) -> None:
        html = (ROOT_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("https://mcpgate.norynta.com", html)
        self.assertIn("$999", html)
        self.assertIn("kpi-break-even", html)
        self.assertNotIn("3x fee", html.lower())
        self.assertNotIn("Annualized Savings", html)
        self.assertIn("DISCLAIMER:", html)
        self.assertNotIn("buy.stripe.com", html)
        # Ensure zero external CDN scripts, stylesheets, or network calls
        self.assertNotRegex(html, r'<script[^>]+src=')
        self.assertNotRegex(html, r'<link[^>]+href=["\']https?://')
        self.assertNotIn("fetch(", html)
        self.assertNotIn("XMLHttpRequest", html)

    def test_js_engine_parity_with_python_via_node(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not available in PATH")

        html = (ROOT_DIR / "index.html").read_text(encoding="utf-8")
        m = re.search(r"<script>(.*)</script>", html, flags=re.DOTALL)
        self.assertIsNotNone(m)
        js_code = m.group(1)

        sample_jsonl = (ROOT_DIR / "sample_data" / "synthetic_otel_7d.jsonl").read_text(encoding="utf-8")
        complex_jsonl = "\n".join(
            [
                json.dumps({"trace_id": "r1", "model": "gpt-4o-mini", "input_tokens": 1_000_000, "output_tokens": 0, "status": "error"}),
                json.dumps({"trace_id": "r1", "model": "gpt-4o-mini", "input_tokens": 0, "output_tokens": 0, "status": "ok", "trace_outcome": "recovered"}),
                json.dumps({"trace_id": "r2", "model": "gpt-4o", "input_tokens": 200, "output_tokens": 50, "cost_usd": 1.0, "status": "ok"}),
                json.dumps({"trace_id": "r3", "tool_name": "db", "cost_usd": 1.0, "status": "ok"}),
                json.dumps({"trace_id": "r3", "tool_name": "db", "cost_usd": 1.0, "status": "ok"}),
                json.dumps({"trace_id": "r3", "tool_name": "db", "cost_usd": 1.0, "status": "timeout"}),
                json.dumps({"trace_id": "r4", "cost_usd": 1.0, "status": "blocked"}),
                json.dumps({"trace_id": "r5", "cost_usd": 1.0, "status": "blocked", "trace_outcome": "success"}),
                json.dumps({"trace_id": "r6", "cost_usd": 1.0, "status": "ok", "trace_outcome": "failed"}),
            ]
        )
        flex_rfc4180_csv = (
            'session_id,action_type,credits_used,unit_cost_usd,outcome_status,crm_record_updated\r\n'
            's1,"lookup, ""order""\nretry",20,,abandoned,false\r\n'
            's1,"lookup, ""order""\nretry",20,,abandoned,false\r\n'
            's1,"lookup, ""order""\nretry",20,,abandoned,false\r\n'
            's2,update_case,20,10.00,abandoned,false\r\n'
            's2,update_case,20,10.00,completed,false\r\n'
        )
        resolution_csv = (
            "conversation_id,billed_usd,customer_reopened_within_72h,human_escalated\n"
            "c1,1.50,true,true\n"
            "c2,1.50,false,true\n"
            "c3,0.99,false,false\n"
        )
        empty_flex = "session_id,action_type,credits_used\n"

        py_results = {
            "sample_jsonl": agent_cost_audit.analyze_jsonl_text(sample_jsonl, 7, 999.0).to_dict(),
            "complex_jsonl": agent_cost_audit.analyze_jsonl_text(complex_jsonl, 7, 999.0).to_dict(),
            "flex_rfc4180": agent_cost_audit.analyze_flex_csv_text(flex_rfc4180_csv, 7, 999.0).to_dict(),
            "resolution_csv": agent_cost_audit.analyze_resolution_csv_text(resolution_csv, 7, 999.0).to_dict(),
            "empty_flex_zero_fee": agent_cost_audit.analyze_flex_csv_text(empty_flex, 7, 0.0).to_dict(),
        }

        payload = json.dumps(
            {
                "sample_jsonl": sample_jsonl,
                "complex_jsonl": complex_jsonl,
                "flex_rfc4180": flex_rfc4180_csv,
                "resolution_csv": resolution_csv,
                "empty_flex": empty_flex,
            }
        )

        node_script = (
            "const vm = require('vm');\n"
            "const ctx = { globalThis: {} };\n"
            "ctx.globalThis = ctx;\n"
            "vm.createContext(ctx);\n"
            f"vm.runInContext({json.dumps(js_code)}, ctx);\n"
            "const A = ctx.AgentCostAudit;\n"
            f"const p = {payload};\n"
            "const out = {\n"
            "  sample_jsonl: A.analyzeJsonlText(p.sample_jsonl, 7, 999.0),\n"
            "  complex_jsonl: A.analyzeJsonlText(p.complex_jsonl, 7, 999.0),\n"
            "  flex_rfc4180: A.analyzeFlexCsvText(p.flex_rfc4180, 7, 999.0),\n"
            "  resolution_csv: A.analyzeResolutionCsvText(p.resolution_csv, 7, 999.0),\n"
            "  empty_flex_zero_fee: A.analyzeFlexCsvText(p.empty_flex, 7, 0.0),\n"
            "};\n"
            "process.stdout.write(JSON.stringify(out));\n"
        )

        proc = subprocess.run([node_bin, "-e", node_script], capture_output=True, text=True, check=True)
        js_results = json.loads(proc.stdout)
        self.assertEqual(js_results, py_results)


if __name__ == "__main__":
    unittest.main()
