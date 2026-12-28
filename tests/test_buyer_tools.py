"""Check the exact budget step in the copyable workflow and the inquiry paths."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]


class BuyerTools(unittest.TestCase):
    def test_runtime_team_price_and_release_example(self):
        for path in ("README.md", "index.html", "scope.html", "support.html", "agent_cost_audit/proxy.py"):
            with self.subTest(path=path):
                copy = (ROOT / path).read_text()
                self.assertIn("$169", copy)
                self.assertNotIn("$499", copy)
        scope = (ROOT / "scope.html").read_text()
        self.assertIn("https://runtime.norynta.com/release-comparison?utm_source=github-scope", scope)
        self.assertIn("$399 once", scope)

    def test_budget_check(self):
        workflow = (ROOT / "examples/agent-budget.yml").read_text()
        script = textwrap.dedent(workflow.split("<<'PY'\n")[1].rsplit("\n          PY", 1)[0])
        for spend, limit, expected in [
            ("113", "120", True), ("113", "113", True), ("113", "110", False),
            ("", "120", False), ("NaN", "120", False), ("0", "-1", False),
            ("113", "Infinity", False),
        ]:
            with self.subTest(spend=spend, limit=limit):
                result = subprocess.run([sys.executable, "-c", script], capture_output=True,
                                        env=dict(os.environ, SPEND=spend, LIMIT_USD=limit))
                self.assertEqual(result.returncode == 0, expected, result.stderr)

    def test_offer_placement_codes(self):
        from html import unescape
        for page, slot in [("README.md", "readme-v1"), ("index.html", "demo-v1")]:
            link = ("https://norynta.com/pilots/agent-cost-audit/?utm_source=github"
                    "&utm_medium=referral&utm_campaign=agent-cost-audit&utm_content=" + slot)
            self.assertEqual(unescape((ROOT / page).read_text()).count(link), 1)

    def test_scope_links_and_no_uploads(self):
        for path, source in [("index.html", "demo"), ("reconcile.html", "invoice"),
                             ("README.md", "repo")]:
            self.assertIn("scope.html?from=" + source, (ROOT / path).read_text())
        html = (ROOT / "scope.html").read_text()
        self.assertIn("connect-src 'none'", html)
        self.assertIn("form-action 'none'", html)
        self.assertIn("mailto:zach@norynta.com?", html)
        for forbidden in ["<textarea", "<form", "fetch(", "localStorage"]:
            self.assertNotIn(forbidden, html)

    def test_workspace_checkout_before_optional_questions(self):
        page = (ROOT / "scope.html").read_text()
        self.assertLess(page.index('id="pay"'), page.index('id="draft"'))
        self.assertIn('aria-describedby="terms"', page)
        self.assertIn("Cancel in the billing portal", page)
        self.assertIn("renews at $169 per month", page)
        self.assertIn("outside the EU and UK", page)
        self.assertIn("$999 fee covers one audit", page)
        self.assertIn("['pilot','team'].includes", page)
        fallback = page.split("<noscript>")[1].split("</noscript>")[0]
        for offer in ["team", "audit", "review"]:
            url = "https://runtime.norynta.com/request/" + offer + "?utm_source=github-scope"
            self.assertIn(url, fallback)
            self.assertIn(url, page.replace(fallback, ""))
        for path, source, offers in [
            ("README.md", "github-readme", ["team", "audit", "review"]),
            ("index.html", "github-demo", ["team", "audit"]),
            ("reconcile.html", "github-invoice", ["audit"]),
            ("support.html", "support-example", ["team", "audit"]),
            ("scope.html", "github-scope", ["team", "audit", "review"]),
        ]:
            text = (ROOT / path).read_text()
            self.assertNotIn("buy.stripe.com", text)
            self.assertNotIn("confirm scope before payment", text.lower())
            for offer in offers:
                self.assertIn(f"https://runtime.norynta.com/request/{offer}?utm_source={source}", text)

    def test_first_outcome_instructions(self):
        text = (ROOT / "README.md").read_text()
        self.assertNotIn("NORYNTA_KEY=nrt_", text)
        self.assertIn("X-Norynta-Trace-Id: job-1042", text)
        self.assertIn('agent-cost-audit outcome job-1042 "$result"', text)
        self.assertIn("https://runtime.norynta.com/docs?utm_source=github-readme", text)
        self.assertIn("https://runtime.norynta.com/demo?utm_source=github-readme", text)
